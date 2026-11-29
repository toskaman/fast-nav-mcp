use std::collections::{HashMap, HashSet};
use std::path::Path;

use rusqlite::Connection;

use crate::indexer::{clean_canonical, open_and_sync};
use crate::provisioner::{git_dirty_paths, has_git_dir};

const MAX_SIG_CHARS: usize = 75;

#[derive(Clone)]
struct SymRow {
    name: String,
    kind: String,
    signature: String,
    start_line: usize,
    end_line: usize,
    parent: String,
}

fn est_tokens(s: &str) -> usize {
    s.len().div_ceil(4)
}

fn clip_sig(sig: &str, max_chars: usize) -> String {
    if sig.chars().count() <= max_chars {
        sig.to_string()
    } else {
        let short: String = sig.chars().take(max_chars.saturating_sub(3)).collect();
        format!("{}...", short)
    }
}

#[allow(dead_code)]
pub fn build_repo_map(
    root: &Path,
    focus_files: &[String],
    max_tokens: usize,
) -> Result<String, String> {
    let conn = open_and_sync(root)?;
    build_repo_map_with_conn(&conn, root, focus_files, max_tokens)
}

pub fn build_repo_map_with_conn(
    conn: &Connection,
    root: &Path,
    focus_files: &[String],
    max_tokens: usize,
) -> Result<String, String> {
    let budget = max_tokens.clamp(128, 16_384);
    let canon = clean_canonical(root);
    let repo_name = canon.file_name().and_then(|n| n.to_str()).unwrap_or("repo");

    // 1. Load files
    let mut id_to_idx: HashMap<i64, usize> = HashMap::new();
    let mut paths: Vec<String> = Vec::new();
    {
        let mut stmt = conn
            .prepare("SELECT id, path FROM files ORDER BY path")
            .map_err(|e| format!("repomap files: {}", e))?;
        let rows = stmt
            .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))
            .map_err(|e| format!("repomap files map: {}", e))?;
        for row in rows.flatten() {
            let idx = paths.len();
            id_to_idx.insert(row.0, idx);
            paths.push(row.1);
        }
    }

    let n = paths.len();
    if n == 0 {
        return Ok(format!(
            "# REPO_MAP root={} files=0 budget=0/{}tok\n(empty repository)",
            repo_name, budget
        ));
    }

    // 2. Load symbols grouped by file index + global symbol->defining_files map
    let mut file_syms: Vec<Vec<SymRow>> = vec![Vec::new(); n];
    let mut def_map: HashMap<String, Vec<usize>> = HashMap::new();
    {
        let mut stmt = conn
            .prepare(
                "SELECT file_id, name, kind, signature, start_line, end_line, parent
                 FROM symbols ORDER BY file_id, start_line",
            )
            .map_err(|e| format!("repomap syms: {}", e))?;
        let rows = stmt
            .query_map([], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    SymRow {
                        name: r.get(1)?,
                        kind: r.get(2)?,
                        signature: r.get(3)?,
                        start_line: r.get::<_, i64>(4)? as usize,
                        end_line: r.get::<_, i64>(5)? as usize,
                        parent: r.get(6)?,
                    },
                ))
            })
            .map_err(|e| format!("repomap syms map: {}", e))?;
        for row in rows.flatten() {
            if let Some(&fidx) = id_to_idx.get(&row.0) {
                def_map.entry(row.1.name.clone()).or_default().push(fidx);
                file_syms[fidx].push(row.1);
            }
        }
    }
    for v in def_map.values_mut() {
        v.sort_unstable();
        v.dedup();
    }

    // 3. Build weighted directed file dependency graph from AST refs -> symbol definitions
    let mut out_edges: Vec<HashMap<usize, f64>> = vec![HashMap::new(); n];
    {
        let mut stmt = conn
            .prepare("SELECT file_id, symbol_name FROM refs")
            .map_err(|e| format!("repomap refs: {}", e))?;
        let rows = stmt
            .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))
            .map_err(|e| format!("repomap refs map: {}", e))?;
        for row in rows.flatten() {
            let Some(&src_idx) = id_to_idx.get(&row.0) else {
                continue;
            };
            let Some(defs) = def_map.get(&row.1) else {
                continue;
            };
            // Skip overly generic symbol names defined in > 12 files
            if defs.len() > 12 {
                continue;
            }
            let w = 1.0 / (defs.len() as f64).sqrt();
            for &dst_idx in defs {
                if dst_idx != src_idx {
                    *out_edges[src_idx].entry(dst_idx).or_insert(0.0) += w;
                    // Smaller reverse edge so callers of focused files also surface
                    *out_edges[dst_idx].entry(src_idx).or_insert(0.0) += w * 0.25;
                }
            }
        }
    }

    // 4. Personalization vector biased on focus_files + git dirty files (skip git spawn if no .git)
    let dirty = if has_git_dir(&canon) {
        git_dirty_paths(&canon)
    } else {
        HashSet::new()
    };
    let norm_focus: Vec<String> = focus_files
        .iter()
        .map(|f| {
            f.replace('\\', "/")
                .trim_start_matches("./")
                .to_ascii_lowercase()
        })
        .collect();

    let mut is_focus = vec![false; n];
    let mut is_dirty = vec![false; n];
    let mut pers = vec![1.0_f64; n];

    for (i, p) in paths.iter().enumerate() {
        let p_low = p.to_ascii_lowercase();
        let matched_focus = norm_focus
            .iter()
            .any(|f| !f.is_empty() && (p_low == *f || p_low.ends_with(&format!("/{}", f))));
        if matched_focus {
            is_focus[i] = true;
            pers[i] += 25.0;
        }
        if dirty.contains(&p_low) {
            is_dirty[i] = true;
            pers[i] += 8.0;
        }
        // Slight boost for files with defined symbols vs plain config/text files
        if !file_syms[i].is_empty() {
            pers[i] += 0.5;
        }
    }
    let pers_sum: f64 = pers.iter().sum();
    for v in &mut pers {
        *v /= pers_sum;
    }

    // 5. Personalized PageRank (d = 0.85, 20 power iterations)
    let out_sums: Vec<f64> = out_edges.iter().map(|m| m.values().sum::<f64>()).collect();
    let d = 0.85_f64;
    let mut rank = pers.clone();
    let mut next_rank = vec![0.0_f64; n];

    for _ in 0..20 {
        next_rank.fill(0.0);
        let mut dangling = 0.0_f64;
        for u in 0..n {
            if out_sums[u] <= 0.0 {
                dangling += rank[u];
            } else {
                let base = d * rank[u] / out_sums[u];
                for (&v, &w) in &out_edges[u] {
                    next_rank[v] += base * w;
                }
            }
        }
        for i in 0..n {
            next_rank[i] += (1.0 - d + d * dangling) * pers[i];
        }
        std::mem::swap(&mut rank, &mut next_rank);
    }

    // 6. Order files: focused first, then descending PageRank score
    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by(|&a, &b| {
        is_focus[b]
            .cmp(&is_focus[a])
            .then_with(|| {
                rank[b]
                    .partial_cmp(&rank[a])
                    .unwrap_or(std::cmp::Ordering::Equal)
            })
            .then_with(|| paths[a].cmp(&paths[b]))
    });

    // 7. Pack elided signatures strictly inside token budget
    let mut body = String::new();
    let header_reserve = 28; // tokens reserved for the final header line
    let mut used_tokens = header_reserve;
    let mut shown_files = 0usize;
    let mut shown_syms = 0usize;
    let mut visited_files: HashSet<usize> = HashSet::new();

    for fidx in order {
        if visited_files.contains(&fidx) {
            continue;
        }
        visited_files.insert(fidx);

        let tag = match (is_focus[fidx], is_dirty[fidx]) {
            (true, true) => " [focus,dirty]",
            (true, false) => " [focus]",
            (false, true) => " [dirty]",
            (false, false) => "",
        };
        let file_line = format!("{}{} ({:.3})\n", paths[fidx], tag, rank[fidx]);
        let fl_tok = est_tokens(&file_line);
        if used_tokens + fl_tok > budget {
            break;
        }
        body.push_str(&file_line);
        used_tokens += fl_tok;
        shown_files += 1;

        let max_syms_for_file = if is_focus[fidx] {
            16
        } else if is_dirty[fidx] {
            8
        } else if n > 50 {
            5
        } else {
            7
        };
        let syms = &file_syms[fidx];
        for (count, s) in syms.iter().enumerate() {
            if count >= max_syms_for_file {
                let omitted = syms.len() - count;
                let more = format!("  ... +{} syms\n", omitted);
                let mt = est_tokens(&more);
                if used_tokens + mt <= budget {
                    body.push_str(&more);
                    used_tokens += mt;
                }
                break;
            }
            let indent = if s.parent.is_empty() { "  " } else { "    " };
            let sig = clip_sig(&s.signature, MAX_SIG_CHARS);
            let line = format!(
                "{}L{}-{} [{}] {}\n",
                indent, s.start_line, s.end_line, s.kind, sig
            );
            let lt = est_tokens(&line);
            if used_tokens + lt > budget {
                break;
            }
            body.push_str(&line);
            used_tokens += lt;
            shown_syms += 1;
        }
    }

    let header = format!(
        "# REPO_MAP root={} files={}/{} syms={} budget={}/{}tok\n",
        repo_name, shown_files, n, shown_syms, used_tokens, budget
    );
    Ok(format!("{}{}", header, body))
}
