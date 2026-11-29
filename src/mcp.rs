use std::collections::HashMap;
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use rusqlite::Connection;
use serde_json::{json, Value};

use crate::indexer::{clean_canonical, open_and_sync, sync_connection};
use crate::provisioner::{ensure_project_optimized, git_focus};
use crate::repomap::build_repo_map_with_conn;
use crate::search::{locate_with_conn, symbol_refs_with_conn};
use crate::slicer::{read_slices_with_conn, SliceTarget};

const SYNC_TTL: Duration = Duration::from_millis(750);

struct SessionCache {
    conns: HashMap<PathBuf, (Connection, Instant)>,
}

impl SessionCache {
    fn new() -> Self {
        Self {
            conns: HashMap::new(),
        }
    }

    fn get_or_sync(&mut self, root: &Path) -> Result<&Connection, String> {
        let canon = clean_canonical(root);
        if !canon.exists() {
            return Err(format!("Root path does not exist: {}", canon.display()));
        }
        let now = Instant::now();
        if !self.conns.contains_key(&canon) {
            let conn = open_and_sync(&canon)?;
            self.conns.insert(canon.clone(), (conn, Instant::now()));
        } else if let Some((conn, last_sync)) = self.conns.get_mut(&canon) {
            if now.duration_since(*last_sync) >= SYNC_TTL {
                sync_connection(conn, &canon)?;
                *last_sync = Instant::now();
            }
        }
        Ok(&self
            .conns
            .get(&canon)
            .ok_or_else(|| "session cache missing entry".to_string())?
            .0)
    }

    fn get_cached(&self, root: &Path) -> Option<&Connection> {
        let canon = clean_canonical(root);
        self.conns.get(&canon).map(|(c, _)| c)
    }
}

/// Ultra-compact 6-tool schema with MCP 2025 ToolAnnotations (strictly <= 600 tokens).
pub fn tool_definitions() -> Value {
    let ro = json!({
        "readOnlyHint": true,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
    });
    let rw = json!({
        "readOnlyHint": false,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
    });
    json!([
        {
            "name": "repo_map",
            "description": "PageRank symbol map (focus/dirty biased).",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string" },
                    "focus_files": { "type": "array", "items": { "type": "string" } },
                    "max_tokens": { "type": "integer", "default": 1024 }
                },
                "required": ["root"]
            }
        },
        {
            "name": "locate",
            "description": "TSV search: symbol, trigram, files, regex.",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string" },
                    "query": { "type": "string" },
                    "mode": { "type": "string", "enum": ["auto", "symbol", "trigram", "files", "regex"], "default": "auto" },
                    "glob": { "type": "string" },
                    "limit": { "type": "integer", "default": 25 }
                },
                "required": ["root", "query"]
            }
        },
        {
            "name": "read_slice",
            "description": "Batch read by AST symbol or lines (full<=120L).",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string" },
                    "targets": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": { "type": "string" },
                                "start_line": { "type": "integer" },
                                "end_line": { "type": "integer" },
                                "symbol": { "type": "string" },
                                "context_lines": { "type": "integer" }
                            },
                            "required": ["path"]
                        }
                    }
                },
                "required": ["targets"]
            }
        },
        {
            "name": "symbol_refs",
            "description": "AST defs/refs + trigram (comments/strings/XAML).",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string" },
                    "symbol": { "type": "string" },
                    "limit": { "type": "integer", "default": 30 }
                },
                "required": ["root", "symbol"]
            }
        },
        {
            "name": "git_focus",
            "description": "Git status, diff stat, commits, hot files.",
            "annotations": ro,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string" }
                },
                "required": ["root"]
            }
        },
        {
            "name": "ensure_project_optimized",
            "description": "Idempotently sync TOKEN_SHIELD markers.",
            "annotations": rw,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string" },
                    "apply": { "type": "boolean", "default": true }
                },
                "required": ["root"]
            }
        }
    ])
}

pub fn schema_stats() -> (usize, usize) {
    let serialized = serde_json::to_string(&tool_definitions()).unwrap_or_default();
    let bytes = serialized.len();
    let approx_tokens = bytes.div_ceil(4);
    (bytes, approx_tokens)
}

pub fn run_stdio() -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = stdout.lock();
    let mut cache = SessionCache::new();

    for line_res in stdin.lock().lines() {
        let line = line_res?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp = match serde_json::from_str::<Value>(trimmed) {
            Ok(req) => handle_request_with_cache(&req, &mut cache),
            Err(e) => Some(json!({
                "jsonrpc": "2.0",
                "id": Value::Null,
                "error": { "code": -32700, "message": format!("Parse error: {}", e) }
            })),
        };
        if let Some(r) = resp {
            let serialized = serde_json::to_string(&r).unwrap_or_default();
            writeln!(out, "{}", serialized)?;
            out.flush()?;
        }
    }
    Ok(())
}

#[allow(dead_code)]
pub fn handle_request(req: &Value) -> Option<Value> {
    let mut cache = SessionCache::new();
    handle_request_with_cache(req, &mut cache)
}

fn handle_request_with_cache(req: &Value, cache: &mut SessionCache) -> Option<Value> {
    let method = req.get("method").and_then(|m| m.as_str()).unwrap_or("");
    let id = req.get("id").cloned();

    // JSON-RPC notifications (no `id`) must never produce a response
    let id = id?;

    match method {
        "initialize" => {
            let client_ver = req
                .get("params")
                .and_then(|p| p.get("protocolVersion"))
                .and_then(|v| v.as_str())
                .unwrap_or("2024-11-05");
            let negotiated = if client_ver.starts_with("2024-")
                || client_ver.starts_with("2025-")
                || client_ver.starts_with("2026-")
            {
                client_ver
            } else {
                "2024-11-05"
            };
            Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": { "listChanged": false }
                    },
                    "serverInfo": {
                        "name": "fast-nav-mcp",
                        "version": env!("CARGO_PKG_VERSION")
                    }
                }
            }))
        }
        "ping" => Some(json!({ "jsonrpc": "2.0", "id": id, "result": {} })),
        "tools/list" => Some(json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": { "tools": tool_definitions() }
        })),
        "resources/list" => Some(json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": { "resources": [] }
        })),
        "prompts/list" => Some(json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": { "prompts": [] }
        })),
        "tools/call" => {
            let params = req.get("params").cloned().unwrap_or(Value::Null);
            let name = params.get("name").and_then(|n| n.as_str()).unwrap_or("");
            let args = params
                .get("arguments")
                .cloned()
                .unwrap_or_else(|| json!({}));
            let (text, is_error) = match dispatch_tool(name, &args, cache) {
                Ok(t) => (t, false),
                Err(e) => (format!("ERR\t{}", e), true),
            };
            Some(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "content": [{ "type": "text", "text": text }],
                    "isError": is_error
                }
            }))
        }
        _ => Some(json!({
            "jsonrpc": "2.0",
            "id": id,
            "error": { "code": -32601, "message": format!("Method not found: {}", method) }
        })),
    }
}

fn req_str<'a>(args: &'a Value, key: &str) -> Result<&'a str, String> {
    args.get(key)
        .and_then(|v| v.as_str())
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| format!("Missing required string parameter '{}'", key))
}

fn dispatch_tool(name: &str, args: &Value, cache: &mut SessionCache) -> Result<String, String> {
    match name {
        "repo_map" => {
            let root = Path::new(req_str(args, "root")?);
            let focus: Vec<String> = args
                .get("focus_files")
                .and_then(|v| v.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|x| x.as_str().map(String::from))
                        .collect()
                })
                .unwrap_or_default();
            let max_tokens = args
                .get("max_tokens")
                .and_then(|v| v.as_u64())
                .unwrap_or(1024) as usize;
            let conn = cache.get_or_sync(root)?;
            build_repo_map_with_conn(conn, root, &focus, max_tokens)
        }
        "locate" => {
            let root = Path::new(req_str(args, "root")?);
            let query = req_str(args, "query")?;
            let mode = args.get("mode").and_then(|v| v.as_str()).unwrap_or("auto");
            let glob = args.get("glob").and_then(|v| v.as_str());
            let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(25) as usize;
            let conn = cache.get_or_sync(root)?;
            locate_with_conn(conn, root, query, mode, glob, limit)
        }
        "read_slice" => {
            let root = args.get("root").and_then(|v| v.as_str()).map(Path::new);
            let raw_targets = args
                .get("targets")
                .ok_or_else(|| "Missing required array parameter 'targets'".to_string())?;
            let targets: Vec<SliceTarget> = serde_json::from_value(raw_targets.clone())
                .map_err(|e| format!("Invalid 'targets': {}", e))?;
            let conn = root.and_then(|r| cache.get_cached(r));
            Ok(read_slices_with_conn(root, conn, &targets))
        }
        "symbol_refs" => {
            let root = Path::new(req_str(args, "root")?);
            let symbol = req_str(args, "symbol")?;
            let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(30) as usize;
            let conn = cache.get_or_sync(root)?;
            symbol_refs_with_conn(conn, root, symbol, limit)
        }
        "git_focus" => {
            let root = Path::new(req_str(args, "root")?);
            git_focus(root)
        }
        "ensure_project_optimized" => {
            let root = Path::new(req_str(args, "root")?);
            let apply = args.get("apply").and_then(|v| v.as_bool()).unwrap_or(true);
            ensure_project_optimized(root, apply)
        }
        _ => Err(format!("Unknown tool '{}'", name)),
    }
}
