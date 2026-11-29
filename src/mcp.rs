use std::io::{self, BufRead, Write};
use std::path::Path;

use serde_json::{json, Value};

use crate::provisioner::{ensure_project_optimized, git_focus};
use crate::repomap::build_repo_map;
use crate::search::{locate, symbol_refs};
use crate::slicer::{read_slices, SliceTarget};

/// Ultra-compact 6-tool schema (~750-850 tokens total, well below 1,500-token cap).
pub fn tool_definitions() -> Value {
    json!([
        {
            "name": "repo_map",
            "description": "PageRank-ranked symbol map biased on focus_files and git dirty files within token budget.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Repo root path" },
                    "focus_files": { "type": "array", "items": { "type": "string" }, "description": "Priority relative paths" },
                    "max_tokens": { "type": "integer", "default": 1024, "description": "Token budget" }
                },
                "required": ["root"]
            }
        },
        {
            "name": "locate",
            "description": "Fast TSV search via symbols, FTS5 trigram, file paths, or parallel regex.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Repo root path" },
                    "query": { "type": "string", "description": "Symbol, literal, path, or regex" },
                    "mode": { "type": "string", "enum": ["auto", "symbol", "trigram", "files", "regex"], "default": "auto" },
                    "glob": { "type": "string", "description": "Optional path glob filter" },
                    "limit": { "type": "integer", "default": 25 }
                },
                "required": ["root", "query"]
            }
        },
        {
            "name": "read_slice",
            "description": "Batch read code by AST symbol or line range; auto-returns full file if <=120 lines.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Optional base dir for relative paths" },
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
            "description": "AST definitions and references plus FTS5 trigram cross-check (catches comments/strings/XAML).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Repo root path" },
                    "symbol": { "type": "string", "description": "Exact symbol name" },
                    "limit": { "type": "integer", "default": 30 }
                },
                "required": ["root", "symbol"]
            }
        },
        {
            "name": "git_focus",
            "description": "Compact git status, diff stat, recent commits, and hot files.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Repo root path" }
                },
                "required": ["root"]
            }
        },
        {
            "name": "ensure_project_optimized",
            "description": "Idempotently checks or installs TOKEN_SHIELD markers without overwriting existing rules.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Project root path" },
                    "apply": { "type": "boolean", "default": true, "description": "Apply changes or dry-run" }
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

    for line_res in stdin.lock().lines() {
        let line = line_res?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp = match serde_json::from_str::<Value>(trimmed) {
            Ok(req) => handle_request(&req),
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

pub fn handle_request(req: &Value) -> Option<Value> {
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
            let (text, is_error) = match dispatch_tool(name, &args) {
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

fn dispatch_tool(name: &str, args: &Value) -> Result<String, String> {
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
            build_repo_map(root, &focus, max_tokens)
        }
        "locate" => {
            let root = Path::new(req_str(args, "root")?);
            let query = req_str(args, "query")?;
            let mode = args.get("mode").and_then(|v| v.as_str()).unwrap_or("auto");
            let glob = args.get("glob").and_then(|v| v.as_str());
            let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(25) as usize;
            locate(root, query, mode, glob, limit)
        }
        "read_slice" => {
            let root = args.get("root").and_then(|v| v.as_str()).map(Path::new);
            let raw_targets = args
                .get("targets")
                .ok_or_else(|| "Missing required array parameter 'targets'".to_string())?;
            let targets: Vec<SliceTarget> = serde_json::from_value(raw_targets.clone())
                .map_err(|e| format!("Invalid 'targets': {}", e))?;
            Ok(read_slices(root, &targets))
        }
        "symbol_refs" => {
            let root = Path::new(req_str(args, "root")?);
            let symbol = req_str(args, "symbol")?;
            let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(30) as usize;
            symbol_refs(root, symbol, limit)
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
