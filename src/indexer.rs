use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, UNIX_EPOCH};

use ignore::{WalkBuilder, WalkState};
use rayon::prelude::*;
use rusqlite::{params, Connection};
use tree_sitter::{Language, Node, Parser};

const MAX_FILE_BYTES: u64 = 1_048_576; // 1 MiB ceiling for text indexing
const SCHEMA_VERSION: i64 = 2;

type WalkedFile = (String, PathBuf, i64, i64);

struct LocalCollector<'a> {
    target: &'a Mutex<Vec<WalkedFile>>,
    items: Vec<WalkedFile>,
}

impl Drop for LocalCollector<'_> {
    fn drop(&mut self) {
        if !self.items.is_empty() {
            if let Ok(mut guard) = self.target.lock() {
                guard.append(&mut self.items);
            }
        }
    }
}

#[derive(Debug, Clone)]
pub struct ExtractedSymbol {
    pub name: String,
    pub kind: String,
    pub signature: String,
    pub start_line: usize,
    pub end_line: usize,
    pub parent: String,
}

#[derive(Debug, Clone)]
pub struct ExtractedRef {
    pub symbol_name: String,
    pub line: usize,
    pub kind: String,
}

struct ParsedFile {
    rel_path: String,
    mtime_ns: i64,
    size: i64,
    hash: String,
    lang: String,
    line_count: i64,
    content: String,
    symbols: Vec<ExtractedSymbol>,
    refs: Vec<ExtractedRef>,
}

/// Strips Windows `\\?\` verbatim prefix after canonicalizing a path.
pub fn clean_canonical(path: &Path) -> PathBuf {
    let canon = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let s = canon.to_string_lossy();
    if let Some(rest) = s.strip_prefix(r"\\?\UNC\") {
        PathBuf::from(format!(r"\\{}", rest))
    } else if let Some(rest) = s.strip_prefix(r"\\?\") {
        PathBuf::from(rest)
    } else {
        canon
    }
}

pub fn normalize_rel_path(root: &Path, path: &Path) -> String {
    let rel = path.strip_prefix(root).unwrap_or(path);
    rel.to_string_lossy().replace('\\', "/")
}

pub fn detect_lang(path: &Path) -> &'static str {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "rs" => "rust",
        "py" | "pyi" => "python",
        "js" | "jsx" | "mjs" | "cjs" => "javascript",
        "ts" | "mts" | "cts" => "typescript",
        "tsx" => "tsx",
        "cs" => "csharp",
        "luau" | "lua" => "luau",
        "ps1" | "psm1" | "psd1" => "powershell",
        "xaml" | "xml" | "csproj" | "sln" => "xaml",
        "html" | "htm" => "html",
        "css" | "scss" | "less" => "css",
        "json" | "jsonc" => "json",
        "toml" | "yaml" | "yml" | "ini" => "config",
        "md" | "mdc" | "txt" => "markdown",
        "c" | "h" | "cpp" | "cc" | "hpp" => "cpp",
        "go" => "go",
        "java" | "kt" => "java",
        "sql" => "sql",
        "sh" | "bash" | "zsh" | "bat" | "cmd" => "shell",
        _ => "text",
    }
}

fn is_skipped_dir_name(name: &str) -> bool {
    let low = name.to_ascii_lowercase();
    matches!(
        low.as_str(),
        ".git"
            | ".hg"
            | ".svn"
            | ".vs"
            | ".idea"
            | ".venv"
            | "venv"
            | "node_modules"
            | "target"
            | "bin"
            | "obj"
            | "__pycache__"
            | ".pytest_cache"
            | ".mypy_cache"
            | ".ruff_cache"
            | ".next"
            | ".nuxt"
            | ".turbo"
            | ".cache"
            | "dist"
            | "build"
            | "out"
            | "packages"
            | "coverage"
            | "logs"
            | "testresults"
    )
}

fn is_skipped_ext(path: &Path) -> bool {
    let ext = match path.extension().and_then(|e| e.to_str()) {
        Some(e) => e.to_ascii_lowercase(),
        None => return false,
    };
    matches!(
        ext.as_str(),
        "png"
            | "jpg"
            | "jpeg"
            | "gif"
            | "webp"
            | "ico"
            | "bmp"
            | "svg"
            | "pdf"
            | "zip"
            | "7z"
            | "rar"
            | "tar"
            | "gz"
            | "bz2"
            | "xz"
            | "exe"
            | "dll"
            | "pdb"
            | "lib"
            | "a"
            | "so"
            | "dylib"
            | "wasm"
            | "pyc"
            | "pyo"
            | "class"
            | "jar"
            | "mp3"
            | "mp4"
            | "wav"
            | "ogg"
            | "avi"
            | "mov"
            | "ttf"
            | "otf"
            | "woff"
            | "woff2"
            | "db"
            | "sqlite"
            | "sqlite3"
            | "wal"
            | "shm"
            | "rbxl"
            | "rbxm"
            | "rbxlx"
            | "fbx"
            | "glb"
            | "gltf"
            | "blend"
            | "lock"
            | "min"
            | "log"
            | "trx"
            | "luac"
            | "tsbuildinfo"
            | "map"
            | "csv"
            | "bak"
            | "tmp"
    )
}

fn cache_base_dir() -> PathBuf {
    #[cfg(windows)]
    {
        std::env::var_os("LOCALAPPDATA")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(std::env::temp_dir)
    }
    #[cfg(target_os = "macos")]
    {
        std::env::var_os("HOME")
            .filter(|v| !v.is_empty())
            .map(|h| PathBuf::from(h).join("Library").join("Caches"))
            .unwrap_or_else(std::env::temp_dir)
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        std::env::var_os("XDG_CACHE_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var_os("HOME")
                    .filter(|v| !v.is_empty())
                    .map(|h| PathBuf::from(h).join(".cache"))
            })
            .unwrap_or_else(std::env::temp_dir)
    }
    #[cfg(not(any(windows, unix)))]
    {
        std::env::temp_dir()
    }
}

pub fn db_path_for_root(root: &Path) -> PathBuf {
    let canon = clean_canonical(root);
    let raw_key = canon.to_string_lossy();
    #[cfg(windows)]
    let key = raw_key.to_ascii_lowercase();
    #[cfg(not(windows))]
    let key = raw_key;
    let hash = blake3::hash(key.as_bytes()).to_hex();
    let base = cache_base_dir().join("FastNavMCP").join("indexes");
    let _ = fs::create_dir_all(&base);
    base.join(format!("{}.db", &hash[..16]))
}

pub fn open_and_sync(root: &Path) -> Result<Connection, String> {
    let canon = clean_canonical(root);
    if !canon.exists() {
        return Err(format!("Root path does not exist: {}", canon.display()));
    }
    let db_path = db_path_for_root(&canon);
    open_and_sync_at(&canon, &db_path)
}

pub fn open_and_sync_at(root: &Path, db_path: &Path) -> Result<Connection, String> {
    let canon = clean_canonical(root);
    if let Some(parent) = db_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut conn = Connection::open(db_path).map_err(|e| format!("sqlite open: {}", e))?;
    conn.busy_timeout(Duration::from_millis(5000))
        .map_err(|e| format!("sqlite busy_timeout: {}", e))?;
    init_schema(&conn)?;
    sync_connection(&mut conn, &canon)?;
    Ok(conn)
}

fn init_schema(conn: &Connection) -> Result<(), String> {
    conn.execute_batch(
        "
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = NORMAL;
        PRAGMA temp_store = MEMORY;
        PRAGMA foreign_keys = ON;
        PRAGMA mmap_size = 268435456;
        PRAGMA cache_size = -64000;
        ",
    )
    .map_err(|e| format!("sqlite pragma init: {}", e))?;

    let user_ver: i64 = conn
        .query_row("PRAGMA user_version", [], |r| r.get(0))
        .unwrap_or(0);
    let has_legacy_fts_content: bool = conn
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='files_fts_content')",
            [],
            |r| r.get::<_, i64>(0),
        )
        .unwrap_or(0)
        != 0;

    if user_ver == SCHEMA_VERSION && !has_legacy_fts_content {
        return Ok(());
    }

    let has_files_table: bool = conn
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='files')",
            [],
            |r| r.get::<_, i64>(0),
        )
        .unwrap_or(0)
        != 0;

    if has_legacy_fts_content || (has_files_table && user_ver < SCHEMA_VERSION) {
        conn.execute_batch(
            "
            DROP TABLE IF EXISTS files_fts;
            DROP TABLE IF EXISTS refs;
            DROP TABLE IF EXISTS symbols;
            DROP TABLE IF EXISTS files;
            VACUUM;
            ",
        )
        .map_err(|e| format!("sqlite schema migrate: {}", e))?;
    }

    conn.execute_batch(
        "
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            blake3 TEXT NOT NULL,
            lang TEXT NOT NULL,
            line_count INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY,
            file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            signature TEXT NOT NULL,
            start_line INTEGER NOT NULL,
            end_line INTEGER NOT NULL,
            parent TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS refs (
            id INTEGER PRIMARY KEY,
            file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            symbol_name TEXT NOT NULL,
            line INTEGER NOT NULL,
            kind TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_id);
        CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name COLLATE NOCASE);
        CREATE INDEX IF NOT EXISTS idx_refs_file ON refs(file_id);
        CREATE INDEX IF NOT EXISTS idx_refs_name ON refs(symbol_name COLLATE NOCASE);

        CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
            content,
            content='',
            contentless_delete=1,
            tokenize='trigram',
            detail='none'
        );

        PRAGMA user_version = 2;
        ",
    )
    .map_err(|e| format!("sqlite schema init: {}", e))
}

pub fn sync_connection(conn: &mut Connection, root: &Path) -> Result<(), String> {
    // 1. Load existing file state (path -> (id, mtime_ns, size))
    let mut existing: HashMap<String, (i64, i64, i64)> = HashMap::new();
    {
        let mut stmt = conn
            .prepare("SELECT id, path, mtime_ns, size FROM files")
            .map_err(|e| format!("select files: {}", e))?;
        let rows = stmt
            .query_map([], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, i64>(2)?,
                    r.get::<_, i64>(3)?,
                ))
            })
            .map_err(|e| format!("query files: {}", e))?;
        for row in rows.flatten() {
            existing.insert(row.1, (row.0, row.2, row.3));
        }
    }

    // 2. Parallel walk respecting .gitignore even without .git and skipping binary/build dirs
    let collected: Mutex<Vec<WalkedFile>> = Mutex::new(Vec::new());
    let walker = WalkBuilder::new(root)
        .standard_filters(true)
        .require_git(false)
        .hidden(false)
        .filter_entry(|entry| {
            if entry.depth() == 0 {
                return true;
            }
            if entry.file_type().is_some_and(|ft| ft.is_dir()) {
                if let Some(name) = entry.file_name().to_str() {
                    if is_skipped_dir_name(name) {
                        return false;
                    }
                }
            }
            true
        })
        .build_parallel();

    walker.run(|| {
        let mut local = LocalCollector {
            target: &collected,
            items: Vec::new(),
        };
        Box::new(move |res| {
            let Ok(entry) = res else {
                return WalkState::Continue;
            };
            if !entry.file_type().is_some_and(|ft| ft.is_file()) {
                return WalkState::Continue;
            }
            let path = entry.path();
            if is_skipped_ext(path) {
                return WalkState::Continue;
            }
            let Ok(meta) = entry.metadata() else {
                return WalkState::Continue;
            };
            let size = meta.len();
            if size > MAX_FILE_BYTES {
                return WalkState::Continue;
            }
            let mtime_ns = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_nanos() as i64)
                .unwrap_or(0);
            let rel = normalize_rel_path(root, path);
            local
                .items
                .push((rel, path.to_path_buf(), mtime_ns, size as i64));
            WalkState::Continue
        })
    });

    let walked = collected.into_inner().unwrap_or_default();
    let mut disk_files: Vec<WalkedFile> = Vec::new();
    let mut seen_paths: HashSet<String> = HashSet::with_capacity(walked.len());

    for (rel, full_path, mtime_ns, size) in walked {
        if !seen_paths.insert(rel.clone()) {
            continue;
        }
        let unchanged = existing
            .get(&rel)
            .map(|&(_, em, es)| em == mtime_ns && es == size)
            .unwrap_or(false);
        if !unchanged {
            disk_files.push((rel, full_path, mtime_ns, size));
        }
    }

    // 3. Identify deleted files
    let deleted_ids: Vec<i64> = existing
        .iter()
        .filter(|(p, _)| !seen_paths.contains(*p))
        .map(|(_, &(id, _, _))| id)
        .collect();

    if disk_files.is_empty() && deleted_ids.is_empty() {
        return Ok(());
    }

    // 4. Parse modified/new files in parallel with rayon
    let parsed: Vec<ParsedFile> = disk_files
        .par_iter()
        .filter_map(|(rel, full_path, mtime_ns, size)| {
            let bytes = fs::read(full_path).ok()?;
            // Skip binary files containing NUL bytes
            if bytes.iter().take(8192).any(|&b| b == 0) {
                return None;
            }
            let content = String::from_utf8(bytes).ok()?;
            let hash = blake3::hash(content.as_bytes()).to_hex().to_string();
            let lang = detect_lang(full_path).to_string();
            let line_count = content.lines().count().max(1) as i64;
            let (symbols, refs) = extract_file_structure(&lang, &content);
            Some(ParsedFile {
                rel_path: rel.clone(),
                mtime_ns: *mtime_ns,
                size: *size,
                hash,
                lang,
                line_count,
                content,
                symbols,
                refs,
            })
        })
        .collect();

    // 5. Commit deletions & upserts inside a single SQLite transaction
    let tx = conn
        .transaction()
        .map_err(|e| format!("sqlite tx begin: {}", e))?;

    {
        let mut del_fts = tx
            .prepare("DELETE FROM files_fts WHERE rowid = ?1")
            .map_err(|e| format!("prep del_fts: {}", e))?;
        let mut del_file = tx
            .prepare("DELETE FROM files WHERE id = ?1")
            .map_err(|e| format!("prep del_file: {}", e))?;

        for id in deleted_ids {
            let _ = del_fts.execute(params![id]);
            let _ = del_file.execute(params![id]);
        }

        let mut ins_file = tx
            .prepare(
                "INSERT INTO files(path, mtime_ns, size, blake3, lang, line_count)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            )
            .map_err(|e| format!("prep ins_file: {}", e))?;
        let mut ins_sym = tx
            .prepare(
                "INSERT INTO symbols(file_id, name, kind, signature, start_line, end_line, parent)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            )
            .map_err(|e| format!("prep ins_sym: {}", e))?;
        let mut ins_ref = tx
            .prepare(
                "INSERT INTO refs(file_id, symbol_name, line, kind)
                 VALUES (?1, ?2, ?3, ?4)",
            )
            .map_err(|e| format!("prep ins_ref: {}", e))?;
        let mut ins_fts = tx
            .prepare("INSERT INTO files_fts(rowid, content) VALUES (?1, ?2)")
            .map_err(|e| format!("prep ins_fts: {}", e))?;

        for pf in parsed {
            if let Some(&(old_id, _, _)) = existing.get(&pf.rel_path) {
                let _ = del_fts.execute(params![old_id]);
                let _ = del_file.execute(params![old_id]);
            }
            ins_file
                .execute(params![
                    pf.rel_path,
                    pf.mtime_ns,
                    pf.size,
                    pf.hash,
                    pf.lang,
                    pf.line_count
                ])
                .map_err(|e| format!("insert file {}: {}", pf.rel_path, e))?;
            let file_id = tx.last_insert_rowid();

            ins_fts
                .execute(params![file_id, pf.content])
                .map_err(|e| format!("insert fts {}: {}", pf.rel_path, e))?;

            for s in pf.symbols {
                ins_sym
                    .execute(params![
                        file_id,
                        s.name,
                        s.kind,
                        s.signature,
                        s.start_line as i64,
                        s.end_line as i64,
                        s.parent
                    ])
                    .map_err(|e| format!("insert sym: {}", e))?;
            }
            for r in pf.refs {
                ins_ref
                    .execute(params![file_id, r.symbol_name, r.line as i64, r.kind])
                    .map_err(|e| format!("insert ref: {}", e))?;
            }
        }
    }

    tx.commit().map_err(|e| format!("sqlite commit: {}", e))?;
    Ok(())
}

fn ts_language_for(lang: &str) -> Option<Language> {
    match lang {
        "rust" => Some(tree_sitter_rust::LANGUAGE.into()),
        "python" => Some(tree_sitter_python::LANGUAGE.into()),
        "javascript" => Some(tree_sitter_javascript::LANGUAGE.into()),
        "typescript" => Some(tree_sitter_typescript::LANGUAGE_TYPESCRIPT.into()),
        "tsx" => Some(tree_sitter_typescript::LANGUAGE_TSX.into()),
        "csharp" => Some(tree_sitter_c_sharp::LANGUAGE.into()),
        _ => None,
    }
}

pub fn extract_file_structure(
    lang: &str,
    source: &str,
) -> (Vec<ExtractedSymbol>, Vec<ExtractedRef>) {
    let lines: Vec<&str> = source.lines().collect();
    if let Some(ts_lang) = ts_language_for(lang) {
        let mut parser = Parser::new();
        if parser.set_language(&ts_lang).is_ok() {
            if let Some(tree) = parser.parse(source, None) {
                let mut syms = Vec::new();
                let mut refs = Vec::new();
                let mut seen_refs: HashSet<(String, usize)> = HashSet::new();
                walk_ts_node(
                    lang,
                    tree.root_node(),
                    source,
                    &lines,
                    "",
                    &mut syms,
                    &mut refs,
                    &mut seen_refs,
                );
                return (syms, refs);
            }
        }
    }
    extract_fallback_structure(lang, &lines)
}

fn compact_signature(lines: &[&str], start_row: usize) -> String {
    let raw = lines.get(start_row).copied().unwrap_or("").trim();
    // Strip trailing opening brace/body while preserving header
    let trimmed = raw
        .split('{')
        .next()
        .unwrap_or(raw)
        .trim()
        .trim_end_matches(':');
    let collapsed: String = trimmed.split_whitespace().collect::<Vec<_>>().join(" ");
    if collapsed.chars().count() > 110 {
        let short: String = collapsed.chars().take(107).collect();
        format!("{}...", short)
    } else {
        collapsed
    }
}

fn node_text<'a>(node: Node<'_>, src: &'a str) -> &'a str {
    node.utf8_text(src.as_bytes()).unwrap_or("")
}

fn is_noise_ident(name: &str) -> bool {
    name.len() < 2
        || matches!(
            name,
            "self"
                | "Self"
                | "this"
                | "super"
                | "true"
                | "false"
                | "null"
                | "None"
                | "Some"
                | "Ok"
                | "Err"
                | "nil"
                | "void"
                | "int"
                | "str"
                | "bool"
                | "float"
                | "string"
                | "number"
                | "object"
                | "any"
                | "var"
                | "let"
                | "const"
                | "return"
                | "if"
                | "else"
                | "for"
                | "while"
                | "new"
                | "len"
                | "print"
                | "println"
                | "console"
                | "log"
                | "String"
                | "Vec"
                | "Option"
                | "Result"
                | "HashMap"
                | "HashSet"
                | "usize"
                | "i32"
                | "i64"
                | "u32"
                | "u64"
                | "f64"
        )
}

fn push_ref(
    name: &str,
    line: usize,
    kind: &str,
    refs: &mut Vec<ExtractedRef>,
    seen: &mut HashSet<(String, usize)>,
) {
    let clean = name.trim();
    if is_noise_ident(clean) {
        return;
    }
    // Extract leaf identifier from scoped/generic names like `foo::bar`, `obj.method`, `Get<T>`
    let leaf_raw = clean
        .rsplit(['.', ':', '?'])
        .find(|s| !s.is_empty())
        .unwrap_or(clean);
    let leaf = leaf_raw.split('<').next().unwrap_or(leaf_raw).trim();
    if is_noise_ident(leaf) {
        return;
    }
    if seen.insert((leaf.to_string(), line)) {
        refs.push(ExtractedRef {
            symbol_name: leaf.to_string(),
            line,
            kind: kind.to_string(),
        });
    }
}

#[allow(clippy::too_many_arguments)]
fn walk_ts_node(
    lang: &str,
    node: Node<'_>,
    src: &str,
    lines: &[&str],
    parent: &str,
    syms: &mut Vec<ExtractedSymbol>,
    refs: &mut Vec<ExtractedRef>,
    seen_refs: &mut HashSet<(String, usize)>,
) {
    let kind = node.kind();
    let start_line = node.start_position().row + 1;
    let end_line = node.end_position().row + 1;
    let mut next_parent = parent.to_string();

    match lang {
        "rust" => match kind {
            "function_item" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    let sym_kind = if parent.is_empty() { "fn" } else { "method" };
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: sym_kind.into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "struct_item" | "enum_item" | "trait_item" | "mod_item" | "type_item"
            | "macro_definition" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    let short_kind = kind
                        .trim_end_matches("_item")
                        .trim_end_matches("_definition");
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: short_kind.into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "impl_item" => {
                if let Some(ty) = node.child_by_field_name("type") {
                    let ty_name = node_text(ty, src)
                        .split('<')
                        .next()
                        .unwrap_or("")
                        .trim()
                        .to_string();
                    if !ty_name.is_empty() {
                        push_ref(&ty_name, start_line, "type", refs, seen_refs);
                        next_parent = ty_name;
                    }
                }
            }
            "call_expression" => {
                if let Some(func) = node.child_by_field_name("function") {
                    push_ref(node_text(func, src), start_line, "call", refs, seen_refs);
                }
            }
            "type_identifier" => {
                push_ref(node_text(node, src), start_line, "type", refs, seen_refs);
            }
            "use_declaration" => {
                collect_identifiers_in_subtree(node, src, start_line, "import", refs, seen_refs);
            }
            _ => {}
        },
        "python" => match kind {
            "class_definition" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: "class".into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "function_definition" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    let sym_kind = if parent.is_empty() { "def" } else { "method" };
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: sym_kind.into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "call" => {
                if let Some(func) = node.child_by_field_name("function") {
                    push_ref(node_text(func, src), start_line, "call", refs, seen_refs);
                }
            }
            "attribute" => {
                if let Some(attr) = node.child_by_field_name("attribute") {
                    push_ref(node_text(attr, src), start_line, "member", refs, seen_refs);
                }
            }
            "import_statement" | "import_from_statement" => {
                collect_identifiers_in_subtree(node, src, start_line, "import", refs, seen_refs);
            }
            _ => {}
        },
        "javascript" | "typescript" | "tsx" => match kind {
            "function_declaration" | "generator_function_declaration" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: "fn".into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "class_declaration" | "abstract_class_declaration" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: "class".into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "method_definition" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: "method".into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "interface_declaration" | "type_alias_declaration" | "enum_declaration" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    let short = kind.split('_').next().unwrap_or("type");
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: short.into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "variable_declarator" => {
                if let (Some(n), Some(v)) = (
                    node.child_by_field_name("name"),
                    node.child_by_field_name("value"),
                ) {
                    if matches!(v.kind(), "arrow_function" | "function_expression" | "class") {
                        let name = node_text(n, src).to_string();
                        if !name.is_empty() && !name.contains('{') {
                            syms.push(ExtractedSymbol {
                                name: name.clone(),
                                kind: "fn".into(),
                                signature: compact_signature(lines, start_line - 1),
                                start_line,
                                end_line,
                                parent: parent.to_string(),
                            });
                            next_parent = name;
                        }
                    }
                }
            }
            "call_expression" => {
                if let Some(func) = node.child_by_field_name("function") {
                    push_ref(node_text(func, src), start_line, "call", refs, seen_refs);
                }
            }
            "new_expression" => {
                if let Some(c) = node.child_by_field_name("constructor") {
                    push_ref(node_text(c, src), start_line, "call", refs, seen_refs);
                }
            }
            "member_expression" => {
                if let Some(prop) = node.child_by_field_name("property") {
                    push_ref(node_text(prop, src), start_line, "member", refs, seen_refs);
                }
            }
            "jsx_opening_element" | "jsx_self_closing_element" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let jsx_name = node_text(n, src);
                    if jsx_name.chars().any(|c| c.is_ascii_uppercase()) || jsx_name.contains('.') {
                        push_ref(jsx_name, start_line, "jsx", refs, seen_refs);
                    }
                }
            }
            "type_identifier" => {
                push_ref(node_text(node, src), start_line, "type", refs, seen_refs);
            }
            "import_statement" => {
                collect_identifiers_in_subtree(node, src, start_line, "import", refs, seen_refs);
            }
            _ => {}
        },
        "csharp" => match kind {
            "class_declaration"
            | "struct_declaration"
            | "interface_declaration"
            | "enum_declaration"
            | "record_declaration" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    let short = kind.trim_end_matches("_declaration");
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: short.into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                    next_parent = name;
                }
            }
            "method_declaration" | "constructor_declaration" | "property_declaration" => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = node_text(n, src).to_string();
                    let short = kind.trim_end_matches("_declaration");
                    syms.push(ExtractedSymbol {
                        name: name.clone(),
                        kind: short.into(),
                        signature: compact_signature(lines, start_line - 1),
                        start_line,
                        end_line,
                        parent: parent.to_string(),
                    });
                }
            }
            "field_declaration" => {
                let mut c = node.walk();
                for child in node.children(&mut c) {
                    if child.kind() != "variable_declaration" {
                        continue;
                    }
                    if let Some(ty) = child.child_by_field_name("type") {
                        if ty.kind() == "identifier" {
                            push_ref(node_text(ty, src), start_line, "type", refs, seen_refs);
                        }
                    }
                    let mut vc = child.walk();
                    for vchild in child.children(&mut vc) {
                        if vchild.kind() != "variable_declarator" {
                            continue;
                        }
                        let mut nc = vchild.walk();
                        let name_node = vchild.child_by_field_name("name").or_else(|| {
                            vchild
                                .named_children(&mut nc)
                                .find(|n| n.kind() == "identifier")
                        });
                        if let Some(n) = name_node {
                            let name = node_text(n, src).to_string();
                            if !name.is_empty() {
                                syms.push(ExtractedSymbol {
                                    name,
                                    kind: "field".into(),
                                    signature: compact_signature(lines, start_line - 1),
                                    start_line,
                                    end_line,
                                    parent: parent.to_string(),
                                });
                            }
                        }
                    }
                }
            }
            "invocation_expression" => {
                if let Some(func) = node.child_by_field_name("function") {
                    push_ref(node_text(func, src), start_line, "call", refs, seen_refs);
                }
            }
            "member_access_expression" | "member_binding_expression" => {
                if let Some(n) = node.child_by_field_name("name") {
                    push_ref(node_text(n, src), start_line, "member", refs, seen_refs);
                }
            }
            "argument" => {
                let mut c = node.walk();
                for child in node.named_children(&mut c) {
                    if child.kind() == "identifier" {
                        push_ref(node_text(child, src), start_line, "arg", refs, seen_refs);
                    }
                }
            }
            "generic_name" => {
                collect_identifiers_in_subtree(node, src, start_line, "type", refs, seen_refs);
            }
            "object_creation_expression" => {
                if let Some(ty) = node.child_by_field_name("type") {
                    push_ref(node_text(ty, src), start_line, "type", refs, seen_refs);
                }
            }
            "using_directive" => {
                collect_identifiers_in_subtree(node, src, start_line, "import", refs, seen_refs);
            }
            _ => {}
        },
        _ => {}
    }

    let mut cursor = node.walk();
    for child in node.children(&mut cursor) {
        walk_ts_node(lang, child, src, lines, &next_parent, syms, refs, seen_refs);
    }
}

fn collect_identifiers_in_subtree(
    node: Node<'_>,
    src: &str,
    line: usize,
    ref_kind: &str,
    refs: &mut Vec<ExtractedRef>,
    seen_refs: &mut HashSet<(String, usize)>,
) {
    if matches!(
        node.kind(),
        "identifier" | "type_identifier" | "dotted_name"
    ) {
        push_ref(node_text(node, src), line, ref_kind, refs, seen_refs);
    }
    let mut cursor = node.walk();
    for child in node.children(&mut cursor) {
        collect_identifiers_in_subtree(child, src, line, ref_kind, refs, seen_refs);
    }
}

/// Lightweight structural extractor for Luau/Lua, PowerShell, XAML, C-like, etc.
fn extract_fallback_structure(
    lang: &str,
    lines: &[&str],
) -> (Vec<ExtractedSymbol>, Vec<ExtractedRef>) {
    // Skip non-code data/doc formats to avoid thousands of bogus call-token refs
    if matches!(lang, "text" | "json" | "markdown" | "config") {
        return (Vec::new(), Vec::new());
    }

    let mut syms: Vec<ExtractedSymbol> = Vec::new();
    let mut refs: Vec<ExtractedRef> = Vec::new();
    let mut seen_refs: HashSet<(String, usize)> = HashSet::new();
    let total = lines.len();

    for (idx, &raw) in lines.iter().enumerate() {
        let line_no = idx + 1;
        let trimmed = raw.trim();
        if trimmed.is_empty()
            || trimmed.starts_with("//")
            || trimmed.starts_with("--")
            || trimmed.starts_with('#')
        {
            continue;
        }

        match lang {
            "xaml" => {
                extract_xaml_line(
                    trimmed,
                    line_no,
                    lines,
                    idx,
                    &mut syms,
                    &mut refs,
                    &mut seen_refs,
                );
            }
            "luau" => {
                let rest = trimmed
                    .strip_prefix("local function ")
                    .or_else(|| trimmed.strip_prefix("function "));
                if let Some(r) = rest {
                    if let Some(name) = r.split('(').next().map(str::trim) {
                        if !name.is_empty() {
                            let leaf = name.rsplit(&['.', ':'][..]).next().unwrap_or(name);
                            let end_line = find_luau_end(lines, idx).min(total);
                            syms.push(ExtractedSymbol {
                                name: leaf.to_string(),
                                kind: "fn".into(),
                                signature: compact_signature(lines, idx),
                                start_line: line_no,
                                end_line,
                                parent: String::new(),
                            });
                        }
                    }
                } else if let Some(r) = trimmed
                    .strip_prefix("export type ")
                    .or_else(|| trimmed.strip_prefix("type "))
                {
                    if let Some(name) = r.split(&['=', '<', ' '][..]).next().map(str::trim) {
                        if is_valid_ident(name) {
                            syms.push(ExtractedSymbol {
                                name: name.to_string(),
                                kind: "type".into(),
                                signature: compact_signature(lines, idx),
                                start_line: line_no,
                                end_line: line_no,
                                parent: String::new(),
                            });
                        }
                    }
                }
            }
            "powershell" => {
                let lower = trimmed.to_ascii_lowercase();
                if lower.starts_with("function ")
                    || lower.starts_with("filter ")
                    || lower.starts_with("class ")
                {
                    let mut parts = trimmed.split_whitespace();
                    let kw = parts.next().unwrap_or("function").to_ascii_lowercase();
                    if let Some(raw_name) = parts.next() {
                        let name = raw_name
                            .split(&['(', '{', ':'][..])
                            .next()
                            .unwrap_or("")
                            .trim();
                        if !name.is_empty() {
                            let end_line = find_brace_end(lines, idx).min(total);
                            syms.push(ExtractedSymbol {
                                name: name.to_string(),
                                kind: if kw == "class" { "class" } else { "fn" }.into(),
                                signature: compact_signature(lines, idx),
                                start_line: line_no,
                                end_line,
                                parent: String::new(),
                            });
                        }
                    }
                }
            }
            _ => {
                // Generic declaration detection (Go, C++, Java, SQL, etc.)
                for (prefix, kind) in [
                    ("class ", "class"),
                    ("struct ", "struct"),
                    ("interface ", "interface"),
                    ("func ", "fn"),
                    ("function ", "fn"),
                    ("def ", "def"),
                ] {
                    if let Some(r) = trimmed.strip_prefix(prefix) {
                        let name = r
                            .split(|c: char| !c.is_ascii_alphanumeric() && c != '_' && c != '-')
                            .next()
                            .unwrap_or("");
                        if is_valid_ident(name) {
                            let end_line = find_brace_end(lines, idx).min(total);
                            syms.push(ExtractedSymbol {
                                name: name.to_string(),
                                kind: kind.into(),
                                signature: compact_signature(lines, idx),
                                start_line: line_no,
                                end_line,
                                parent: String::new(),
                            });
                            break;
                        }
                    }
                }
            }
        }

        // Lightweight call extraction `ident(` for cross-file PageRank edges
        extract_call_tokens(trimmed, line_no, &mut refs, &mut seen_refs);
    }

    (syms, refs)
}

fn find_xml_attr<'a>(line: &'a str, attr: &str) -> Option<&'a str> {
    let mut search_from = 0;
    while let Some(rel_pos) = line[search_from..].find(attr) {
        let abs = search_from + rel_pos;
        let boundary_ok = abs == 0
            || matches!(
                line.as_bytes()[abs - 1],
                b' ' | b'\t' | b'<' | b'\r' | b'\n'
            );
        let after_name = abs + attr.len();
        if boundary_ok {
            let rest = line[after_name..].trim_start();
            if let Some(after_eq) = rest.strip_prefix('=') {
                let val_start = after_eq.trim_start();
                if let Some(&quote) = val_start.as_bytes().first() {
                    if quote == b'"' || quote == b'\'' {
                        let inner = &val_start[1..];
                        if let Some(end_q) = inner.find(quote as char) {
                            return Some(&inner[..end_q]);
                        }
                    }
                }
            }
        }
        search_from = after_name;
    }
    None
}

fn extract_xaml_line(
    line: &str,
    line_no: usize,
    lines: &[&str],
    idx: usize,
    syms: &mut Vec<ExtractedSymbol>,
    refs: &mut Vec<ExtractedRef>,
    seen_refs: &mut HashSet<(String, usize)>,
) {
    if let Some(val) = find_xml_attr(line, "x:Class") {
        let leaf = val.rsplit('.').next().unwrap_or(val).trim();
        if is_valid_ident(leaf) {
            syms.push(ExtractedSymbol {
                name: leaf.to_string(),
                kind: "class".into(),
                signature: compact_signature(lines, idx),
                start_line: line_no,
                end_line: line_no,
                parent: String::new(),
            });
        }
    }

    if let Some(val) = find_xml_attr(line, "x:Name") {
        let clean = val.trim();
        if is_valid_ident(clean) {
            syms.push(ExtractedSymbol {
                name: clean.to_string(),
                kind: "name".into(),
                signature: compact_signature(lines, idx),
                start_line: line_no,
                end_line: line_no,
                parent: String::new(),
            });
        }
    }

    for marker in ["Binding ", "x:Bind "] {
        let mut search_from = 0;
        while let Some(rel_pos) = line[search_from..].find(marker) {
            let abs = search_from + rel_pos;
            let preceded_ok =
                abs == 0 || matches!(line.as_bytes()[abs - 1], b'{' | b' ' | b'\t' | b',' | b'=');
            let after = abs + marker.len();
            if preceded_ok && after < line.len() {
                let expr = line[after..]
                    .split([',', '}', '"', '\''])
                    .next()
                    .unwrap_or("")
                    .trim();
                let path_expr = expr
                    .strip_prefix("Path=")
                    .or_else(|| expr.strip_prefix("path="))
                    .unwrap_or(expr)
                    .trim();
                if !path_expr.is_empty() && !path_expr.contains('=') {
                    for seg in path_expr.split('.') {
                        let clean = seg.split(['[', '(', ' ']).next().unwrap_or("").trim();
                        if is_valid_ident(clean) {
                            push_ref(clean, line_no, "xaml_bind", refs, seen_refs);
                        }
                    }
                }
            }
            search_from = after;
        }
    }

    for marker in ["StaticResource ", "DynamicResource "] {
        let mut search_from = 0;
        while let Some(rel_pos) = line[search_from..].find(marker) {
            let abs = search_from + rel_pos;
            let preceded_ok =
                abs == 0 || matches!(line.as_bytes()[abs - 1], b'{' | b' ' | b'\t' | b',' | b'=');
            let after = abs + marker.len();
            if preceded_ok && after < line.len() {
                let raw = line[after..]
                    .split([',', '}', '"', '\'', ' ', '\t'])
                    .next()
                    .unwrap_or("")
                    .trim();
                let key = raw.strip_prefix("ResourceKey=").unwrap_or(raw).trim();
                if is_valid_ident(key) {
                    push_ref(key, line_no, "xaml_res", refs, seen_refs);
                }
            }
            search_from = after;
        }
    }
}

fn is_valid_ident(s: &str) -> bool {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) if c.is_ascii_alphabetic() || c == '_' => {
            chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
        }
        _ => false,
    }
}

fn find_luau_end(lines: &[&str], start_idx: usize) -> usize {
    let start_indent = lines[start_idx].len() - lines[start_idx].trim_start().len();
    for (i, &l) in lines.iter().enumerate().skip(start_idx + 1) {
        let t = l.trim();
        let indent = l.len() - l.trim_start().len();
        if (t == "end" || t.starts_with("end)")) && indent <= start_indent {
            return i + 1;
        }
    }
    (start_idx + 1).min(lines.len())
}

fn find_brace_end(lines: &[&str], start_idx: usize) -> usize {
    let mut depth: i32 = 0;
    let mut opened = false;
    for (i, &l) in lines.iter().enumerate().skip(start_idx) {
        for ch in l.chars() {
            if ch == '{' {
                depth += 1;
                opened = true;
            } else if ch == '}' {
                depth -= 1;
                if opened && depth <= 0 {
                    return i + 1;
                }
            }
        }
        if !opened && i > start_idx + 2 {
            break;
        }
    }
    start_idx + 1
}

fn extract_call_tokens(
    line: &str,
    line_no: usize,
    refs: &mut Vec<ExtractedRef>,
    seen: &mut HashSet<(String, usize)>,
) {
    let bytes = line.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b == b'(' && i > 0 {
            let mut j = i;
            while j > 0 {
                let c = bytes[j - 1] as char;
                if c.is_ascii_alphanumeric() || c == '_' || c == '-' {
                    j -= 1;
                } else {
                    break;
                }
            }
            if j < i {
                let ident = &line[j..i];
                if is_valid_ident(ident) {
                    push_ref(ident, line_no, "call", refs, seen);
                }
            }
        }
    }
}
