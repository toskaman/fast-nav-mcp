mod indexer;
mod mcp;
mod provisioner;
mod repomap;
mod search;
mod slicer;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--version" || a == "-V") {
        println!("fast-nav-mcp {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    if args.iter().any(|a| a == "--schema-stats") {
        let (bytes, tokens) = mcp::schema_stats();
        println!("tools=6 schema_bytes={} est_tokens={}", bytes, tokens);
        return;
    }
    if let Err(e) = mcp::run_stdio() {
        eprintln!("fast-nav-mcp fatal: {}", e);
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::Path;

    use rusqlite::Connection;
    use serde_json::json;
    use tempfile::TempDir;

    use crate::indexer::{db_path_for_root, open_and_sync_at, sync_connection};
    use crate::mcp::{handle_request, schema_stats, tool_definitions};
    use crate::provisioner::{ensure_project_optimized, git_focus, MARKER_END, MARKER_START};
    use crate::repomap::build_repo_map_with_conn;
    use crate::search::{
        build_trigram_fts_query, glob_match, locate_with_conn, symbol_refs_with_conn,
    };
    use crate::slicer::{read_slices, read_slices_with_conn, SliceTarget};

    fn create_sample_repo() -> TempDir {
        let dir = TempDir::new().expect("tempdir");
        let r = dir.path();
        fs::create_dir_all(r.join("src")).unwrap();
        fs::create_dir_all(r.join("scripts")).unwrap();

        fs::write(
            r.join("src/engine.rs"),
            r#"pub struct CoreEngine {
    pub tick_rate: u32,
}

impl CoreEngine {
    pub fn compute_score(base: f64, mult: f64) -> f64 {
        base * mult
    }
}
"#,
        )
        .unwrap();

        fs::write(
            r.join("src/pipeline.rs"),
            r#"use crate::engine::CoreEngine;

// NOTE: compute_score is also referenced in balance docs
pub fn resolve_batch(raw: f64) -> f64 {
    let label = "compute_score";
    let _ = label;
    CoreEngine::compute_score(raw, 1.5)
}
"#,
        )
        .unwrap();

        fs::write(
            r.join("src/service.cs"),
            r#"namespace AcmeCore {
    public class OrderInventoryService {
        public int CountOrders(string ownerId) {
            return ownerId.Length;
        }
    }
}
"#,
        )
        .unwrap();

        fs::write(
            r.join("src/app.ts"),
            r#"export interface OrderDto { id: string; }
export function formatOrderLabel(order: OrderDto): string {
    return order.id.toUpperCase();
}
"#,
        )
        .unwrap();

        fs::write(
            r.join("scripts/worker.luau"),
            r#"local function SpawnWorker(workerId: string)
    return workerId
end
"#,
        )
        .unwrap();

        fs::write(
            r.join("scripts/deploy.ps1"),
            r#"function Invoke-ServiceDeploy {
    param([string]$Env)
    Write-Output "Deploying $Env"
}
"#,
        )
        .unwrap();

        fs::write(
            r.join("src/i18n.py"),
            "# -*- coding: utf-8 -*-\ndef format_resume():\n    return \"café_résumé_日本語\"\n",
        )
        .unwrap();

        dir
    }

    #[test]
    fn test_schema_budget_under_1500_tokens() {
        let (bytes, tokens) = schema_stats();
        assert!(bytes > 200);
        assert!(
            tokens <= 600,
            "MCP schema exceeded 600-token cap: {} tokens ({} bytes)",
            tokens,
            bytes
        );

        let tools = tool_definitions();
        let arr = tools.as_array().unwrap();
        assert_eq!(arr.len(), 6);
        for t in arr {
            let name = t["name"].as_str().unwrap();
            let ann = &t["annotations"];
            assert_eq!(ann["destructiveHint"], false);
            assert_eq!(ann["idempotentHint"], true);
            assert_eq!(ann["openWorldHint"], false);
            if name == "ensure_project_optimized" {
                assert_eq!(ann["readOnlyHint"], false);
            } else {
                assert_eq!(ann["readOnlyHint"], true);
            }
        }
    }

    #[test]
    fn test_db_path_for_root_and_utf8_content() {
        let repo = create_sample_repo();
        let db_path = db_path_for_root(repo.path());
        assert_eq!(db_path.extension().and_then(|e| e.to_str()), Some("db"));
        assert!(db_path.to_string_lossy().contains("FastNavMCP"));

        let path_upper = db_path_for_root(Path::new("FastNavCaseProbe/Alpha"));
        let path_lower = db_path_for_root(Path::new("FastNavCaseProbe/alpha"));
        #[cfg(windows)]
        assert_eq!(path_upper, path_lower);
        #[cfg(not(windows))]
        assert_ne!(path_upper, path_lower);

        let db = repo.path().join("_test_utf8.db");
        let conn = open_and_sync_at(repo.path(), &db).unwrap();
        let utf8_res =
            locate_with_conn(&conn, repo.path(), "café_résumé", "trigram", None, 10).unwrap();
        assert!(
            utf8_res.contains("src/i18n.py"),
            "utf8_res was: {}",
            utf8_res
        );
    }

    #[test]
    fn test_fts5_trigram_and_locate_modes() {
        let repo = create_sample_repo();
        let db = repo.path().join("_test_idx.db");
        let conn = open_and_sync_at(repo.path(), &db).unwrap();

        let q = build_trigram_fts_query("compute_score").unwrap();
        assert!(q.contains(" AND "));

        // Symbol search across Rust, C#, TS, Luau, PowerShell
        let sym_res = locate_with_conn(
            &conn,
            repo.path(),
            "OrderInventoryService",
            "symbol",
            None,
            10,
        )
        .unwrap();
        assert!(
            sym_res.contains("src/service.cs"),
            "sym_res was: {}",
            sym_res
        );

        let luau_res =
            locate_with_conn(&conn, repo.path(), "SpawnWorker", "symbol", None, 10).unwrap();
        assert!(luau_res.contains("scripts/worker.luau"));

        let ps_res = locate_with_conn(
            &conn,
            repo.path(),
            "Invoke-ServiceDeploy",
            "symbol",
            None,
            10,
        )
        .unwrap();
        assert!(ps_res.contains("scripts/deploy.ps1"));

        // Trigram literal search (contentless_delete + detail='none')
        let tri_res =
            locate_with_conn(&conn, repo.path(), "balance docs", "trigram", None, 10).unwrap();
        assert!(tri_res.contains("src/pipeline.rs"));

        // Glob-filtered regex search
        let rgx_res =
            locate_with_conn(&conn, repo.path(), r"format\w+", "regex", Some("*.ts"), 10).unwrap();
        assert!(rgx_res.contains("src/app.ts"));
        assert!(!rgx_res.contains("src/pipeline.rs"));

        // Files mode
        let file_res =
            locate_with_conn(&conn, repo.path(), "engine.rs", "files", None, 10).unwrap();
        assert!(file_res.contains("src/engine.rs"));

        assert!(glob_match("**/*.rs", "src/engine.rs"));
        assert!(!glob_match("*.ts", "src/engine.rs"));
    }

    #[test]
    fn test_fts5_contentless_delete_and_legacy_migration() {
        let repo = create_sample_repo();
        let db = repo.path().join("_test_contentless.db");

        // Seed a legacy v1 FTS5 DB that creates `files_fts_content`
        {
            let legacy = Connection::open(&db).unwrap();
            legacy
                .execute_batch(
                    "CREATE VIRTUAL TABLE files_fts USING fts5(path UNINDEXED, content, tokenize='trigram', detail='none');",
                )
                .unwrap();
            let has_legacy: i64 = legacy
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='files_fts_content')",
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            assert_eq!(has_legacy, 1);
        }

        // Opening with v2 auto-migrates and eliminates files_fts_content
        let mut conn = open_and_sync_at(repo.path(), &db).unwrap();
        let has_content_table: i64 = conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='files_fts_content')",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(has_content_table, 0, "files_fts_content must not exist");

        let hit_before =
            locate_with_conn(&conn, repo.path(), "balance docs", "trigram", None, 10).unwrap();
        assert!(hit_before.contains("src/pipeline.rs"));

        // Verify contentless_delete=1 supports incremental file deletion cleanly
        fs::remove_file(repo.path().join("src/pipeline.rs")).unwrap();
        sync_connection(&mut conn, repo.path()).unwrap();
        let hit_after =
            locate_with_conn(&conn, repo.path(), "balance docs", "trigram", None, 10).unwrap();
        assert!(
            !hit_after.contains("src/pipeline.rs"),
            "deleted file still appeared: {}",
            hit_after
        );
    }

    #[test]
    fn test_gitignore_respected_without_git_dir_and_case_insensitive_skips() {
        let dir = TempDir::new().unwrap();
        let root = dir.path();
        // Intentionally NO `.git` directory
        fs::write(root.join(".gitignore"), "ignored_out/\n*.secret\n").unwrap();
        fs::create_dir_all(root.join("ignored_out")).unwrap();
        fs::create_dir_all(root.join("Build")).unwrap();
        fs::create_dir_all(root.join("Logs")).unwrap();
        fs::create_dir_all(root.join("TestResults")).unwrap();
        fs::create_dir_all(root.join("src")).unwrap();

        fs::write(root.join("ignored_out/skip.rs"), "pub fn ignored_fn() {}\n").unwrap();
        fs::write(root.join("token.secret"), "TOP_SECRET_VALUE\n").unwrap();
        fs::write(root.join("Build/gen.cs"), "public class Generated {}\n").unwrap();
        fs::write(root.join("Logs/app.log"), "INFO starting\n").unwrap();
        fs::write(root.join("TestResults/run.trx"), "<TestRun />\n").unwrap();
        fs::write(root.join("src/compiled.luac"), "bytecode_stub\n").unwrap();
        fs::write(root.join("src/kept.cs"), "public class KeptService {}\n").unwrap();

        let db = dir.path().join("_test_nogit.db");
        let conn = open_and_sync_at(root, &db).unwrap();

        let files = locate_with_conn(&conn, root, "*", "files", None, 50).unwrap();
        assert!(files.contains("src/kept.cs"), "files was: {}", files);
        assert!(!files.contains("ignored_out/skip.rs"));
        assert!(!files.contains("token.secret"));
        assert!(!files.contains("Build/gen.cs"));
        assert!(!files.contains("Logs/app.log"));
        assert!(!files.contains("TestResults/run.trx"));
        assert!(!files.contains("compiled.luac"));
    }

    #[test]
    fn test_csharp_member_access_and_xaml_binding_symbol_refs() {
        let dir = TempDir::new().unwrap();
        let root = dir.path();
        fs::create_dir_all(root.join("ViewModels")).unwrap();
        fs::create_dir_all(root.join("Views")).unwrap();
        fs::create_dir_all(root.join("web")).unwrap();
        fs::create_dir_all(root.join("scripts")).unwrap();

        fs::write(
            root.join("ViewModels/CameraViewModel.cs"),
            r#"using System.Collections.Generic;
namespace Insecam.ViewModels {
    public class CameraViewModel {
        private readonly StreamConfig _streamConfig;
        public bool HasMultipleStreams { get; set; }

        public bool Check(CameraViewModel vm) {
            var a = vm.HasMultipleStreams;
            var b = vm?.HasMultipleStreams ?? false;
            Notify(nameof(HasMultipleStreams));
            var list = new List<StreamConfig>();
            return a || b || list.Count > 0;
        }
    }
}
"#,
        )
        .unwrap();

        fs::write(
            root.join("Views/CameraCard.xaml"),
            r#"<UserControl x:Class="Insecam.Views.CameraCard">
    <Border x:Name="MultiBadge" Visibility="{Binding HasMultipleStreams, Converter={StaticResource BoolToVis}}" />
</UserControl>
"#,
        )
        .unwrap();

        fs::write(
            root.join("web/CameraCard.tsx"),
            r#"export function CameraCard(props: { active: boolean }) {
    return <StatusBadge active={props.active} />;
}
"#,
        )
        .unwrap();

        fs::write(
            root.join("scripts/probe.py"),
            "def inspect(cam):\n    return cam.stream_url\n",
        )
        .unwrap();

        let db = dir.path().join("_test_cs_xaml.db");
        let conn = open_and_sync_at(root, &db).unwrap();

        let refs = symbol_refs_with_conn(&conn, root, "HasMultipleStreams", 30).unwrap();
        assert!(refs.contains("## DEFS (1)"), "refs was:\n{}", refs);
        assert!(
            refs.contains("ViewModels/CameraViewModel.cs\t8\tast+text"),
            "missing member_access_expression ast+text:\n{}",
            refs
        );
        assert!(
            refs.contains("ViewModels/CameraViewModel.cs\t9\tast+text"),
            "missing member_binding_expression ast+text:\n{}",
            refs
        );
        assert!(
            refs.contains("ViewModels/CameraViewModel.cs\t10\tast+text"),
            "missing nameof argument ast+text:\n{}",
            refs
        );
        assert!(
            refs.contains("Views/CameraCard.xaml\t2\tast+text"),
            "missing XAML Binding ast+text:\n{}",
            refs
        );

        let res_refs = symbol_refs_with_conn(&conn, root, "BoolToVis", 20).unwrap();
        assert!(
            res_refs.contains("Views/CameraCard.xaml\t2\tast+text"),
            "missing XAML StaticResource ast+text:\n{}",
            res_refs
        );

        let field_sym = locate_with_conn(&conn, root, "_streamConfig", "symbol", None, 10).unwrap();
        assert!(field_sym.contains("ViewModels/CameraViewModel.cs"));

        let xaml_sym = locate_with_conn(&conn, root, "MultiBadge", "symbol", None, 10).unwrap();
        assert!(xaml_sym.contains("Views/CameraCard.xaml"));

        let jsx_refs = symbol_refs_with_conn(&conn, root, "StatusBadge", 10).unwrap();
        assert!(jsx_refs.contains("web/CameraCard.tsx\t2\tast+text"));

        let py_refs = symbol_refs_with_conn(&conn, root, "stream_url", 10).unwrap();
        assert!(py_refs.contains("scripts/probe.py\t2\tast+text"));
    }

    #[test]
    fn test_pagerank_repomap_focus_and_budget() {
        let repo = create_sample_repo();
        let db = repo.path().join("_test_map.db");
        let conn = open_and_sync_at(repo.path(), &db).unwrap();

        let map =
            build_repo_map_with_conn(&conn, repo.path(), &["src/pipeline.rs".to_string()], 512)
                .unwrap();

        assert!(map.starts_with("# REPO_MAP "));
        assert!(map.contains("src/pipeline.rs [focus]"));
        assert!(map.contains("compute_score"));
        // Verify token budget respected
        let approx_tokens = map.len().div_ceil(4);
        assert!(
            approx_tokens <= 560,
            "Exceeded budget: {} tokens",
            approx_tokens
        );
    }

    #[test]
    fn test_symbol_refs_catches_ast_plus_comments_and_strings() {
        let repo = create_sample_repo();
        let db = repo.path().join("_test_refs.db");
        let conn = open_and_sync_at(repo.path(), &db).unwrap();

        let res = symbol_refs_with_conn(&conn, repo.path(), "compute_score", 20).unwrap();
        assert!(res.contains("## DEFS (1)"));
        assert!(res.contains("src/engine.rs\t6\tmethod"));
        // Line 3 is a comment, line 5 is a string literal, line 7 is an AST call
        assert!(res.contains("src/pipeline.rs\t7\tast+text"));
        assert!(res.contains("src/pipeline.rs\t3\ttext"));
        assert!(res.contains("src/pipeline.rs\t5\ttext"));
    }

    #[test]
    fn test_read_slice_symbol_range_and_small_file_fallback() {
        let repo = create_sample_repo();
        // Create a 160-line file to verify truncation + symbol slicing
        let mut big = String::new();
        for i in 1..=140 {
            big.push_str(&format!("// padding line {}\n", i));
        }
        big.push_str("pub fn target_bottom_fn(x: i32) -> i32 {\n    x + 42\n}\n");
        fs::write(repo.path().join("src/big.rs"), big).unwrap();

        let db = repo.path().join("_test_slice.db");
        let conn = open_and_sync_at(repo.path(), &db).unwrap();

        let targets = [
            // Small file (<=120L) with no range -> auto-full
            SliceTarget {
                path: "src/engine.rs".into(),
                start_line: None,
                end_line: None,
                symbol: None,
                context_lines: None,
            },
            // Large file (>120L) by AST symbol (SQLite fast-path)
            SliceTarget {
                path: "src/big.rs".into(),
                start_line: None,
                end_line: None,
                symbol: Some("target_bottom_fn".into()),
                context_lines: Some(1),
            },
            // Explicit line range
            SliceTarget {
                path: "src/big.rs".into(),
                start_line: Some(10),
                end_line: Some(12),
                symbol: None,
                context_lines: None,
            },
        ];

        let out_fast = read_slices_with_conn(Some(repo.path()), Some(&conn), &targets);
        let out_fallback = read_slices(Some(repo.path()), &targets);

        for out in [&out_fast, &out_fallback] {
            assert!(out.contains("[full<=120L]"));
            assert!(out.contains("[symbol=target_bottom_fn]"));
            assert!(out.contains("x + 42"));
            assert!(out.contains("10|// padding line 10"));
            assert!(out.contains("12|// padding line 12"));
        }
    }

    #[test]
    fn test_ensure_project_optimized_is_idempotent_and_non_destructive() {
        let dir = TempDir::new().unwrap();
        let root = dir.path();

        // Pre-existing project rules that MUST never be lost
        let custom_rules = "# My Custom Project Rules\n- Never break CoreEngine invariants.\n";
        fs::write(root.join("CLAUDE.md"), custom_rules).unwrap();
        fs::create_dir_all(root.join(".cursor/rules")).unwrap();
        fs::write(
            root.join(".cursor/rules/existing.mdc"),
            "existing cursor rule",
        )
        .unwrap();
        fs::write(
            root.join(".mcp.json"),
            r#"{"mcpServers":{"other":{"command":"echo","args":[]}}}"#,
        )
        .unwrap();

        // 1. Dry-run check
        let dry = ensure_project_optimized(root, false).unwrap();
        assert!(dry.contains("missing_markers\tCLAUDE.md\twould_prepend_block"));
        assert_eq!(
            fs::read_to_string(root.join("CLAUDE.md")).unwrap(),
            custom_rules
        );

        // 2. Apply once -> prepends CLAUDE.md cleanly preserving custom rules
        let applied = ensure_project_optimized(root, true).unwrap();
        assert!(applied.contains("injected\tCLAUDE.md\tprepended_preserving_existing"));
        assert!(applied.contains("created\t.cursor/rules/token-shield.mdc"));
        assert!(applied.contains("updated\t.mcp.json"));

        let claude_after = fs::read_to_string(root.join("CLAUDE.md")).unwrap();
        assert!(
            claude_after.starts_with(MARKER_START),
            "CLAUDE.md should prepend TOKEN_SHIELD block:\n{}",
            claude_after
        );
        assert!(claude_after.contains(MARKER_END));
        assert!(claude_after.ends_with(custom_rules));
        assert_eq!(
            fs::read_to_string(root.join(".cursor/rules/existing.mdc")).unwrap(),
            "existing cursor rule"
        );
        let mcp_after = fs::read_to_string(root.join(".mcp.json")).unwrap();
        assert!(mcp_after.contains("\"other\""));
        assert!(mcp_after.contains("\"fast-nav\""));

        // 3. Re-apply -> 100% idempotent no-op
        let second = ensure_project_optimized(root, true).unwrap();
        assert!(second.contains("up_to_date\tCLAUDE.md"));
        assert!(second.contains("up_to_date\t.cursor/rules/token-shield.mdc"));
        assert!(second.contains("up_to_date\t.mcp.json"));
    }

    #[test]
    fn test_mcp_jsonrpc_handshake_and_git_focus_fallback() {
        let init = handle_request(&json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": { "protocolVersion": "2025-03-26" }
        }))
        .unwrap();
        assert_eq!(init["result"]["protocolVersion"], "2025-03-26");

        let list = handle_request(&json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list"
        }))
        .unwrap();
        assert_eq!(list["result"]["tools"].as_array().unwrap().len(), 6);

        // Notification must return None
        assert!(handle_request(&json!({
            "jsonrpc": "2.0",
            "method": "notifications/initialized"
        }))
        .is_none());

        // Non-git dir returns graceful marker instead of failing
        let tmp = TempDir::new().unwrap();
        let gf = git_focus(tmp.path()).unwrap();
        assert!(gf.contains("GIT_FOCUS") || gf.contains("## STATUS"));
    }
}
