use std::collections::HashSet;
use std::fs;
use std::path::Path;

use grep_regex::RegexMatcherBuilder;
use grep_searcher::{Searcher, SearcherBuilder, Sink, SinkMatch};
use rayon::prelude::*;
use rusqlite::{params, Connection};

use crate::indexer::{clean_canonical, open_and_sync};

#[derive(Debug, Clone)]
struct Hit {
    path: String,
    line: usize,
    kind: String,
    snippet: String,
}

/// Fast 1D-DP glob matcher supporting `*`, `?`, and `**` (case-insensitive on Windows).
pub fn glob_match(pattern: &str, text: &str) -> bool {
    let p_norm = pattern.replace('\\', "/");
    let t_norm = text.replace('\\', "/");
    let (p_str, t_str) = if cfg!(windows) {
        (p_norm.to_ascii_lowercase(), t_norm.to_ascii_lowercase())
    } else {
        (p_norm, t_norm)
    };
    let p: Vec<char> = p_str.chars().collect();
    let t: Vec<char> = t_str.chars().collect();
    let (m, n) = (p.len(), t.len());
    let mut dp = vec![false; n + 1];
    dp[0] = true;

    for i in 1..=m {
        let pc = p[i - 1];
        let is_double_star = pc == '*' && ((i >= 2 && p[i - 2] == '*') || (i < m && p[i] == '*'));
        let mut prev_diag = dp[0];
        dp[0] = pc == '*' && dp[0];

        for j in 1..=n {
            let saved = dp[j];
            let tc = t[j - 1];
            if pc == '*' {
                if is_double_star {
                    dp[j] = saved || dp[j - 1];
                } else {
                    // Single `*` matches anything except `/`
                    dp[j] = saved || (tc != '/' && dp[j - 1]);
                }
            } else if pc == '?' {
                dp[j] = tc != '/' && prev_diag;
            } else {
                dp[j] = pc == tc && prev_diag;
            }
            prev_diag = saved;
        }
    }
    dp[n]
}

fn matches_glob(glob: Option<&str>, path: &str) -> bool {
    match glob {
        None | Some("") => true,
        Some(g) => {
            if glob_match(g, path) {
                return true;
            }
            // Allow bare patterns like "*.rs" to match nested paths
            if !g.contains('/') && !g.contains('\\') {
                let fname = path.rsplit('/').next().unwrap_or(path);
                return glob_match(g, fname);
            }
            false
        }
    }
}

/// Decomposes a literal query into distinct single-token 3-char trigrams joined by `AND`.
/// Required because SQLite FTS5 `detail='none'` forbids multi-token phrase queries.
pub fn build_trigram_fts_query(query: &str) -> Option<String> {
    let chars: Vec<char> = query.chars().collect();
    if chars.len() < 3 {
        return None;
    }
    let mut seen: HashSet<String> = HashSet::new();
    let mut parts: Vec<String> = Vec::new();
    for win in chars.windows(3) {
        let tri: String = win.iter().collect();
        let lower = tri.to_lowercase();
        if seen.insert(lower) {
            let escaped = tri.replace('"', "\"\"");
            parts.push(format!("\"{}\"", escaped));
            if parts.len() >= 16 {
                break;
            }
        }
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join(" AND "))
    }
}

fn compact_snippet(s: &str) -> String {
    let clean = s.trim().replace('\t', " ");
    if clean.chars().count() > 140 {
        let short: String = clean.chars().take(137).collect();
        format!("{}...", short)
    } else {
        clean
    }
}

fn looks_like_regex(q: &str) -> bool {
    q.contains(".*")
        || q.contains(".+")
        || q.contains("\\b")
        || q.contains("\\d")
        || q.contains("\\s")
        || q.contains("\\w")
        || (q.contains('[') && q.contains(']'))
        || q.contains('|')
        || q.starts_with('^')
        || q.ends_with('$')
}

fn contains_ci(line: &str, q_low: &str, q_is_ascii: bool) -> bool {
    if q_is_ascii && line.is_ascii() {
        let needle = q_low.as_bytes();
        let hay = line.as_bytes();
        if needle.is_empty() {
            return true;
        }
        hay.windows(needle.len())
            .any(|w| w.eq_ignore_ascii_case(needle))
    } else {
        line.to_lowercase().contains(q_low)
    }
}

/// Computes an exact exclusive upper bound for SQLite `COLLATE NOCASE` prefix range scans.
fn nocase_prefix_upper(query: &str) -> Option<String> {
    if query.is_empty() || !query.is_ascii() {
        return None;
    }
    let mut bytes = query.to_ascii_lowercase().into_bytes();
    let last = *bytes.last()?;
    if matches!(last, b'a'..=b'z' | b'0'..=b'9' | b'_' | b'-') {
        *bytes.last_mut()? = last + 1;
        String::from_utf8(bytes).ok()
    } else {
        None
    }
}

#[allow(dead_code)]
pub fn locate(
    root: &Path,
    query: &str,
    mode: &str,
    glob: Option<&str>,
    limit: usize,
) -> Result<String, String> {
    let conn = open_and_sync(root)?;
    locate_with_conn(&conn, root, query, mode, glob, limit)
}

pub fn locate_with_conn(
    conn: &Connection,
    root: &Path,
    query: &str,
    mode: &str,
    glob: Option<&str>,
    limit: usize,
) -> Result<String, String> {
    let limit = limit.clamp(1, 200);
    let q = query.trim();
    if q.is_empty() {
        return Err("Empty query".into());
    }
    let canon = clean_canonical(root);
    let mut hits: Vec<Hit> = Vec::new();
    let mut seen: HashSet<(String, usize)> = HashSet::new();

    fn push_hit(hits: &mut Vec<Hit>, seen: &mut HashSet<(String, usize)>, limit: usize, h: Hit) {
        if hits.len() < limit && seen.insert((h.path.clone(), h.line)) {
            hits.push(h);
        }
    }

    match mode {
        "symbol" => {
            for h in search_symbols(conn, q, glob, limit)? {
                push_hit(&mut hits, &mut seen, limit, h);
            }
        }
        "files" => {
            for h in search_files(conn, q, glob, limit)? {
                push_hit(&mut hits, &mut seen, limit, h);
            }
        }
        "trigram" => {
            for h in search_trigram_or_grep(conn, &canon, q, glob, limit)? {
                push_hit(&mut hits, &mut seen, limit, h);
            }
        }
        "regex" => {
            for h in search_regex_parallel(conn, &canon, q, glob, limit)? {
                push_hit(&mut hits, &mut seen, limit, h);
            }
        }
        _ => {
            // Auto cascade: symbols -> files (if path-like) -> trigram or regex
            if !looks_like_regex(q) {
                for h in search_symbols(conn, q, glob, limit)? {
                    push_hit(&mut hits, &mut seen, limit, h);
                }
                if hits.len() < limit && (q.contains('/') || q.contains('\\') || q.contains('.')) {
                    let rem = limit - hits.len();
                    for h in search_files(conn, q, glob, rem)? {
                        push_hit(&mut hits, &mut seen, limit, h);
                    }
                }
                if hits.len() < limit {
                    let rem = limit - hits.len();
                    for h in search_trigram_or_grep(conn, &canon, q, glob, rem)? {
                        push_hit(&mut hits, &mut seen, limit, h);
                    }
                }
            } else {
                for h in search_regex_parallel(conn, &canon, q, glob, limit)? {
                    push_hit(&mut hits, &mut seen, limit, h);
                }
            }
        }
    }

    let mut out = format!(
        "PATH\tLINE\tKIND\tSNIPPET\t# hits={} mode={}\n",
        hits.len(),
        mode
    );
    for h in hits {
        out.push_str(&format!(
            "{}\t{}\t{}\t{}\n",
            h.path, h.line, h.kind, h.snippet
        ));
    }
    Ok(out)
}

fn search_symbols(
    conn: &Connection,
    query: &str,
    glob: Option<&str>,
    limit: usize,
) -> Result<Vec<Hit>, String> {
    let fetch_lim = (limit * 4).max(40) as i64;
    let mut out: Vec<Hit> = Vec::new();
    let mut seen: HashSet<(String, usize)> = HashSet::new();

    let mut collect_row = |h: Hit| -> bool {
        if out.len() < limit && matches_glob(glob, &h.path) && seen.insert((h.path.clone(), h.line))
        {
            out.push(h);
        }
        out.len() >= limit
    };

    // Fast-path 1: exact index seek on idx_symbols_name (COLLATE NOCASE)
    {
        let mut stmt = conn
            .prepare(
                "SELECT f.path, s.start_line, s.kind, s.signature
                 FROM symbols s
                 JOIN files f ON f.id = s.file_id
                 WHERE s.name = ?1 COLLATE NOCASE
                 ORDER BY f.path, s.start_line
                 LIMIT ?2",
            )
            .map_err(|e| format!("symbol exact query: {}", e))?;
        let rows = stmt
            .query_map(params![query, fetch_lim], |r| {
                Ok(Hit {
                    path: r.get(0)?,
                    line: r.get::<_, i64>(1)? as usize,
                    kind: format!("sym:{}", r.get::<_, String>(2)?),
                    snippet: compact_snippet(&r.get::<_, String>(3)?),
                })
            })
            .map_err(|e| format!("symbol exact rows: {}", e))?;
        for r in rows.flatten() {
            if collect_row(r) {
                return Ok(out);
            }
        }
    }

    // Fast-path 2: prefix B-tree range scan on idx_symbols_name (COLLATE NOCASE)
    if let Some(upper) = nocase_prefix_upper(query) {
        let mut stmt = conn
            .prepare(
                "SELECT f.path, s.start_line, s.kind, s.signature
                 FROM symbols s
                 JOIN files f ON f.id = s.file_id
                 WHERE s.name >= ?1 COLLATE NOCASE
                   AND s.name < ?2 COLLATE NOCASE
                   AND s.name != ?1 COLLATE NOCASE
                 ORDER BY length(s.name), f.path, s.start_line
                 LIMIT ?3",
            )
            .map_err(|e| format!("symbol prefix query: {}", e))?;
        let rows = stmt
            .query_map(params![query, upper, fetch_lim], |r| {
                Ok(Hit {
                    path: r.get(0)?,
                    line: r.get::<_, i64>(1)? as usize,
                    kind: format!("sym:{}", r.get::<_, String>(2)?),
                    snippet: compact_snippet(&r.get::<_, String>(3)?),
                })
            })
            .map_err(|e| format!("symbol prefix rows: {}", e))?;
        for r in rows.flatten() {
            if collect_row(r) {
                return Ok(out);
            }
        }
    }

    // Fallback: substring LIKE '%...%' only if index fast-paths didn't fill limit
    let like_contains = format!("%{}%", query);
    let mut stmt = conn
        .prepare(
            "SELECT f.path, s.start_line, s.kind, s.signature
             FROM symbols s
             JOIN files f ON f.id = s.file_id
             WHERE s.name LIKE ?1 COLLATE NOCASE
             ORDER BY length(s.name), f.path, s.start_line
             LIMIT ?2",
        )
        .map_err(|e| format!("symbol contains query: {}", e))?;
    let rows = stmt
        .query_map(params![like_contains, fetch_lim], |r| {
            Ok(Hit {
                path: r.get(0)?,
                line: r.get::<_, i64>(1)? as usize,
                kind: format!("sym:{}", r.get::<_, String>(2)?),
                snippet: compact_snippet(&r.get::<_, String>(3)?),
            })
        })
        .map_err(|e| format!("symbol contains rows: {}", e))?;

    for r in rows.flatten() {
        if collect_row(r) {
            break;
        }
    }
    Ok(out)
}

fn search_files(
    conn: &Connection,
    query: &str,
    glob: Option<&str>,
    limit: usize,
) -> Result<Vec<Hit>, String> {
    let q_low = query.replace('\\', "/").to_ascii_lowercase();
    let mut stmt = conn
        .prepare("SELECT path, lang, line_count FROM files ORDER BY path")
        .map_err(|e| format!("files query: {}", e))?;
    let rows = stmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, i64>(2)?,
            ))
        })
        .map_err(|e| format!("files rows: {}", e))?;

    let mut out = Vec::new();
    for (path, lang, lines) in rows.flatten() {
        if !matches_glob(glob, &path) {
            continue;
        }
        let p_low = path.to_ascii_lowercase();
        if q_low == "." || p_low.contains(&q_low) || matches_glob(Some(&q_low), &p_low) {
            out.push(Hit {
                path,
                line: 1,
                kind: "file".into(),
                snippet: format!("lang={} lines={}", lang, lines),
            });
            if out.len() >= limit {
                break;
            }
        }
    }
    Ok(out)
}

fn search_trigram_or_grep(
    conn: &Connection,
    root: &Path,
    query: &str,
    glob: Option<&str>,
    limit: usize,
) -> Result<Vec<Hit>, String> {
    let Some(fts_expr) = build_trigram_fts_query(query) else {
        // Queries shorter than 3 chars cannot use trigram index -> literal grep fallback
        let escaped = regex_escape(query);
        return search_regex_parallel(conn, root, &escaped, glob, limit);
    };

    let mut stmt = match conn.prepare(
        "SELECT f.path
         FROM files_fts
         JOIN files f ON f.id = files_fts.rowid
         WHERE files_fts MATCH ?1
         LIMIT 250",
    ) {
        Ok(s) => s,
        Err(_) => {
            let escaped = regex_escape(query);
            return search_regex_parallel(conn, root, &escaped, glob, limit);
        }
    };

    let candidate_paths: Vec<String> =
        match stmt.query_map(params![fts_expr], |r| r.get::<_, String>(0)) {
            Ok(rows) => rows.flatten().filter(|p| matches_glob(glob, p)).collect(),
            Err(_) => {
                let escaped = regex_escape(query);
                return search_regex_parallel(conn, root, &escaped, glob, limit);
            }
        };

    if candidate_paths.is_empty() {
        return Ok(Vec::new());
    }

    let q_low = query.to_lowercase();
    let q_is_ascii = q_low.is_ascii();
    let per_file_cap = limit;

    let mut hits: Vec<Hit> = candidate_paths
        .par_iter()
        .flat_map_iter(|rel_path| {
            let full = root.join(rel_path);
            let Ok(content) = fs::read_to_string(&full) else {
                return Vec::new();
            };
            let mut local = Vec::new();
            for (idx, line) in content.lines().enumerate() {
                if contains_ci(line, &q_low, q_is_ascii) {
                    local.push(Hit {
                        path: rel_path.clone(),
                        line: idx + 1,
                        kind: "text".into(),
                        snippet: compact_snippet(line),
                    });
                    if local.len() >= per_file_cap {
                        break;
                    }
                }
            }
            local
        })
        .collect();

    hits.sort_by(|a, b| a.path.cmp(&b.path).then_with(|| a.line.cmp(&b.line)));
    hits.truncate(limit);
    Ok(hits)
}

struct LineCollector {
    matches: Vec<(usize, String)>,
    limit: usize,
}

impl Sink for LineCollector {
    type Error = std::io::Error;

    fn matched(&mut self, _searcher: &Searcher, mat: &SinkMatch<'_>) -> Result<bool, Self::Error> {
        let line_no = mat.line_number().unwrap_or(0) as usize;
        let text = String::from_utf8_lossy(mat.bytes());
        self.matches.push((line_no, compact_snippet(&text)));
        Ok(self.matches.len() < self.limit)
    }
}

fn search_regex_parallel(
    conn: &Connection,
    root: &Path,
    pattern: &str,
    glob: Option<&str>,
    limit: usize,
) -> Result<Vec<Hit>, String> {
    let matcher = RegexMatcherBuilder::new()
        .case_smart(true)
        .build(pattern)
        .map_err(|e| format!("invalid regex '{}': {}", pattern, e))?;

    let mut paths: Vec<String> = Vec::new();
    {
        let mut stmt = conn
            .prepare("SELECT path FROM files ORDER BY path")
            .map_err(|e| format!("regex files: {}", e))?;
        let rows = stmt
            .query_map([], |r| r.get::<_, String>(0))
            .map_err(|e| format!("regex rows: {}", e))?;
        for p in rows.flatten() {
            if matches_glob(glob, &p) {
                paths.push(p);
            }
        }
    }

    let per_file_cap = limit.min(20);
    let mut hits: Vec<Hit> = paths
        .par_iter()
        .map_init(
            || SearcherBuilder::new().line_number(true).build(),
            |searcher, rel_path| {
                let full = root.join(rel_path);
                let mut collector = LineCollector {
                    matches: Vec::new(),
                    limit: per_file_cap,
                };
                if searcher
                    .search_path(&matcher, &full, &mut collector)
                    .is_ok()
                {
                    collector
                        .matches
                        .into_iter()
                        .map(|(line, snippet)| Hit {
                            path: rel_path.clone(),
                            line,
                            kind: "regex".into(),
                            snippet,
                        })
                        .collect::<Vec<_>>()
                } else {
                    Vec::new()
                }
            },
        )
        .flatten()
        .collect();

    hits.sort_by(|a, b| a.path.cmp(&b.path).then_with(|| a.line.cmp(&b.line)));
    hits.truncate(limit);
    Ok(hits)
}

fn regex_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() * 2);
    for c in s.chars() {
        if matches!(
            c,
            '\\' | '.' | '+' | '*' | '?' | '(' | ')' | '|' | '[' | ']' | '{' | '}' | '^' | '$'
        ) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

fn contains_word_ci(haystack: &str, needle_lower: &str) -> bool {
    let h_low = haystack.to_lowercase();
    let mut start = 0;
    while let Some(pos) = h_low[start..].find(needle_lower) {
        let abs = start + pos;
        let end = abs + needle_lower.len();
        let before_ok = abs == 0
            || !h_low[..abs]
                .chars()
                .next_back()
                .map(|c| c.is_alphanumeric() || c == '_')
                .unwrap_or(false);
        let after_ok = end >= h_low.len()
            || !h_low[end..]
                .chars()
                .next()
                .map(|c| c.is_alphanumeric() || c == '_')
                .unwrap_or(false);
        if before_ok && after_ok {
            return true;
        }
        start = abs + needle_lower.len().max(1);
    }
    false
}

/// Returns AST definitions + AST graph refs + FTS5 trigram lexical cross-check
/// (catches comments, string literals, XAML bindings, and dynamic configs).
#[allow(dead_code)]
pub fn symbol_refs(root: &Path, symbol: &str, limit: usize) -> Result<String, String> {
    let conn = open_and_sync(root)?;
    symbol_refs_with_conn(&conn, root, symbol, limit)
}

pub fn symbol_refs_with_conn(
    conn: &Connection,
    root: &Path,
    symbol: &str,
    limit: usize,
) -> Result<String, String> {
    let sym = symbol.trim();
    if sym.is_empty() {
        return Err("Empty symbol".into());
    }
    let limit = limit.clamp(1, 200);
    let canon = clean_canonical(root);

    // 1. Definitions from symbols table (uses idx_symbols_name COLLATE NOCASE)
    let mut defs: Vec<(String, usize, String, String)> = Vec::new();
    let mut def_keys: HashSet<(String, usize)> = HashSet::new();
    {
        let mut stmt = conn
            .prepare(
                "SELECT f.path, s.start_line, s.kind, s.signature
                 FROM symbols s
                 JOIN files f ON f.id = s.file_id
                 WHERE s.name = ?1 COLLATE NOCASE
                 ORDER BY f.path, s.start_line
                 LIMIT ?2",
            )
            .map_err(|e| format!("symbol_refs defs: {}", e))?;
        let rows = stmt
            .query_map(params![sym, limit as i64], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)? as usize,
                    r.get::<_, String>(2)?,
                    compact_snippet(&r.get::<_, String>(3)?),
                ))
            })
            .map_err(|e| format!("symbol_refs defs rows: {}", e))?;
        for r in rows.flatten() {
            def_keys.insert((r.0.clone(), r.1));
            defs.push(r);
        }
    }

    // 2. AST graph references from refs table (uses idx_refs_name COLLATE NOCASE)
    let mut ast_keys: HashSet<(String, usize)> = HashSet::new();
    let mut ast_refs: Vec<(String, usize, String)> = Vec::new();
    {
        let mut stmt = conn
            .prepare(
                "SELECT f.path, r.line, r.kind
                 FROM refs r
                 JOIN files f ON f.id = r.file_id
                 WHERE r.symbol_name = ?1 COLLATE NOCASE
                 ORDER BY f.path, r.line
                 LIMIT ?2",
            )
            .map_err(|e| format!("symbol_refs ast: {}", e))?;
        let rows = stmt
            .query_map(params![sym, (limit * 2) as i64], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)? as usize,
                    r.get::<_, String>(2)?,
                ))
            })
            .map_err(|e| format!("symbol_refs ast rows: {}", e))?;
        for r in rows.flatten() {
            if !def_keys.contains(&(r.0.clone(), r.1)) && ast_keys.insert((r.0.clone(), r.1)) {
                ast_refs.push(r);
            }
        }
    }

    // 3. Trigram / lexical cross-check (catches comments, strings, XAML, configs)
    let text_hits = search_trigram_or_grep(conn, &canon, sym, None, limit * 3)?;
    let sym_low = sym.to_lowercase();

    let mut combined: Vec<(String, usize, String, String)> = Vec::new();
    let mut seen: HashSet<(String, usize)> = HashSet::new();

    // First merge text hits that are word-bounded (annotating whether AST also saw them)
    for h in text_hits {
        if def_keys.contains(&(h.path.clone(), h.line)) {
            continue;
        }
        if !contains_word_ci(&h.snippet, &sym_low) {
            continue;
        }
        if seen.insert((h.path.clone(), h.line)) {
            let src_tag = if ast_keys.contains(&(h.path.clone(), h.line)) {
                "ast+text"
            } else {
                "text"
            };
            combined.push((h.path, h.line, src_tag.into(), h.snippet));
        }
    }

    // Add any AST-only refs not yet included
    for (path, line, kind) in ast_refs {
        if seen.insert((path.clone(), line)) {
            combined.push((path, line, format!("ast:{}", kind), String::new()));
        }
    }

    combined.sort_by(|a, b| {
        // Prioritize ast+text, then ast:*, then text-only (comments/strings/XAML)
        let prio = |s: &str| match s {
            "ast+text" => 0,
            x if x.starts_with("ast") => 1,
            _ => 2,
        };
        prio(&a.2)
            .cmp(&prio(&b.2))
            .then_with(|| a.0.cmp(&b.0))
            .then_with(|| a.1.cmp(&b.1))
    });
    combined.truncate(limit);

    let mut out = format!("## DEFS ({})\nPATH\tLINE\tKIND\tSIGNATURE\n", defs.len());
    for (p, l, k, sig) in defs {
        out.push_str(&format!("{}\t{}\t{}\t{}\n", p, l, k, sig));
    }
    out.push_str(&format!(
        "## REFS ({})\nPATH\tLINE\tSRC\tSNIPPET\n",
        combined.len()
    ));
    for (p, l, src_tag, snip) in combined {
        out.push_str(&format!("{}\t{}\t{}\t{}\n", p, l, src_tag, snip));
    }
    Ok(out)
}
