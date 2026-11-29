use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::process::Command;

use serde_json::{json, Value};

use crate::indexer::clean_canonical;

pub const MARKER_START: &str = "<!-- TOKEN_SHIELD_START -->";
pub const MARKER_END: &str = "<!-- TOKEN_SHIELD_END -->";

/// 100% static KV-cache-friendly rule block (zero timestamps or dynamic variables).
pub const TOKEN_SHIELD_BLOCK: &str = "<!-- TOKEN_SHIELD_START -->
## Token Shield & FastNav Protocol (Static)

### 1. File Targeting (MCP First)
- Start any repo task with `git_focus(root)` and `repo_map(root, focus_files?, max_tokens=1024)`.
- Locate files, symbols, or literals with `locate(root, query, mode=\"auto\"|\"symbol\"|\"trigram\"|\"files\"|\"regex\")`.
- Read code in batches via `read_slice(targets)` (AST symbol or line range; auto-reads files <=120 lines).
- Fallback only if MCP unavailable: `rg` / `fd` / `ast-grep` (`sg`). Never dump files >150 lines without a target.

### 2. Token Shield & Precision
- Before any rename or refactor, run `symbol_refs(root, symbol)` (AST + trigram catches comments, strings, XAML).
- Isolate noisy multi-file exploration, search, or test-log triage in subagents; return compact summaries only.
- Apply surgical edits; for repetitive multi-hunk refactors across files, run a deterministic Python/AST script.
- Wrap verbose CLI checks (`git status/diff/log`, `dotnet test`, `pytest`, `cargo test`) with `rtk` fail-open.
- Fail-open invariant: never hide, summarize away, or truncate stderr, compiler errors, stack traces, or exit != 0 output.
- Prose style: Caveman-concise, zero filler, direct facts; keep code, identifiers, paths, and error text verbatim.

### 3. Project Auto-Optimization
- If a workspace contains source code and lacks `TOKEN_SHIELD_START` in project rules, call `ensure_project_optimized(root, apply=true)` once.
<!-- TOKEN_SHIELD_END -->";

const CURSOR_RULE_CONTENT: &str = "---
description: Token Shield & FastNav MCP navigation protocol
globs:
alwaysApply: true
---
<!-- TOKEN_SHIELD_START -->
## Token Shield & FastNav Protocol (Static)

### 1. File Targeting (MCP First)
- Start any repo task with `git_focus(root)` and `repo_map(root, focus_files?, max_tokens=1024)`.
- Locate files, symbols, or literals with `locate(root, query, mode=\"auto\"|\"symbol\"|\"trigram\"|\"files\"|\"regex\")`.
- Read code in batches via `read_slice(targets)` (AST symbol or line range; auto-reads files <=120 lines).
- Fallback only if MCP unavailable: `rg` / `fd` / `ast-grep` (`sg`). Never dump files >150 lines without a target.

### 2. Token Shield & Precision
- Before any rename or refactor, run `symbol_refs(root, symbol)` (AST + trigram catches comments, strings, XAML).
- Isolate noisy multi-file exploration, search, or test-log triage in subagents; return compact summaries only.
- Apply surgical edits; for repetitive multi-hunk refactors across files, run a deterministic Python/AST script.
- Wrap verbose CLI checks (`git status/diff/log`, `dotnet test`, `pytest`, `cargo test`) with `rtk` fail-open.
- Fail-open invariant: never hide, summarize away, or truncate stderr, compiler errors, stack traces, or exit != 0 output.
- Prose style: Caveman-concise, zero filler, direct facts; keep code, identifiers, paths, and error text verbatim.

### 3. Project Auto-Optimization
- If a workspace contains source code and lacks `TOKEN_SHIELD_START` in project rules, call `ensure_project_optimized(root, apply=true)` once.
<!-- TOKEN_SHIELD_END -->
";

fn run_git(root: &Path, args: &[&str]) -> Result<String, String> {
    let output = Command::new("git")
        .arg("-C")
        .arg(root)
        .args(args)
        .output()
        .map_err(|e| format!("git exec error: {}", e))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return Err(if stderr.is_empty() {
            format!("git exit {}", output.status)
        } else {
            stderr
        });
    }
    Ok(String::from_utf8_lossy(&output.stdout).to_string())
}

pub fn git_dirty_paths(root: &Path) -> HashSet<String> {
    let mut set = HashSet::new();
    let Ok(out) = run_git(root, &["status", "--porcelain"]) else {
        return set;
    };
    for line in out.lines() {
        if line.len() > 3 {
            let path_part = line[3..].trim();
            let target = path_part.rsplit(" -> ").next().unwrap_or(path_part);
            let clean = target
                .trim_matches('"')
                .replace('\\', "/")
                .to_ascii_lowercase();
            if !clean.is_empty() {
                set.insert(clean);
            }
        }
    }
    set
}

pub fn git_focus(root: &Path) -> Result<String, String> {
    let canon = clean_canonical(root);
    if !canon.exists() {
        return Err(format!("Root path does not exist: {}", canon.display()));
    }

    let status = match run_git(&canon, &["status", "--short", "--branch"]) {
        Ok(s) => s,
        Err(e) => {
            return Ok(format!(
                "# GIT_FOCUS root={} [not_git: {}]\n",
                canon.display(),
                e
            ))
        }
    };
    let diff_stat = run_git(&canon, &["diff", "--stat"]).unwrap_or_default();
    let staged_stat = run_git(&canon, &["diff", "--cached", "--stat"]).unwrap_or_default();
    let recent = run_git(
        &canon,
        &[
            "log",
            "-n",
            "5",
            "--name-only",
            "--pretty=format:COMMIT\t%h\t%cr\t%s",
        ],
    )
    .unwrap_or_default();

    // Collect recent hot files (deduplicated, max 12)
    let mut hot_files: Vec<String> = Vec::new();
    let mut seen_hot: HashSet<String> = HashSet::new();
    let mut commits: Vec<String> = Vec::new();
    for line in recent.lines() {
        let t = line.trim();
        if t.is_empty() {
            continue;
        }
        if let Some(rest) = t.strip_prefix("COMMIT\t") {
            commits.push(rest.to_string());
        } else if seen_hot.insert(t.to_string()) && hot_files.len() < 12 {
            hot_files.push(t.replace('\\', "/"));
        }
    }

    let mut out = String::new();
    out.push_str("## STATUS\n");
    if status.trim().is_empty() {
        out.push_str("(clean)\n");
    } else {
        for line in status.lines().take(40) {
            out.push_str(line);
            out.push('\n');
        }
    }

    if !staged_stat.trim().is_empty() {
        out.push_str("## STAGED_DIFF\n");
        out.push_str(staged_stat.trim_end());
        out.push('\n');
    }
    if !diff_stat.trim().is_empty() {
        out.push_str("## WORKTREE_DIFF\n");
        out.push_str(diff_stat.trim_end());
        out.push('\n');
    }
    if !commits.is_empty() {
        out.push_str("## RECENT_COMMITS\n");
        for c in commits {
            out.push_str(&c);
            out.push('\n');
        }
    }
    if !hot_files.is_empty() {
        out.push_str("## HOT_FILES\n");
        for f in hot_files {
            out.push_str(&f);
            out.push('\n');
        }
    }
    Ok(out)
}

/// Idempotently checks and injects/updates `TOKEN_SHIELD` markers without ever overwriting existing rules.
pub fn ensure_project_optimized(root: &Path, apply: bool) -> Result<String, String> {
    let canon = clean_canonical(root);
    if !canon.exists() || !canon.is_dir() {
        return Err(format!(
            "Project root is not a valid directory: {}",
            canon.display()
        ));
    }

    let mut rows: Vec<(String, String, String)> = Vec::new(); // (status, rel_file, detail)

    // 1. Detect existing instruction files; never overwrite outside markers
    let candidates = ["AGENTS.md", "CLAUDE.md", "GEMINI.md", ".agents/AGENTS.md"];
    let mut found_any = false;

    for rel in candidates {
        let full = canon.join(rel);
        if full.exists() && full.is_file() {
            found_any = true;
            let (status, detail) = sync_marked_file(&full, TOKEN_SHIELD_BLOCK, apply)?;
            rows.push((status, rel.to_string(), detail));
        }
    }

    // If no instruction file exists yet, create AGENTS.md
    if !found_any {
        let full = canon.join("AGENTS.md");
        if apply {
            fs::write(&full, format!("{}\n", TOKEN_SHIELD_BLOCK))
                .map_err(|e| format!("write AGENTS.md: {}", e))?;
            rows.push((
                "created".into(),
                "AGENTS.md".into(),
                "new_file_with_block".into(),
            ));
        } else {
            rows.push(("missing".into(), "AGENTS.md".into(), "would_create".into()));
        }
    }

    // 2. Normalize CRLF check for sync_marked_file
    // 2b. Maintain .agents/rules/token-shield.md and .cursor/rules/token-shield.mdc
    for (rel_path, desired_body) in [
        (
            ".agents/rules/token-shield.md",
            format!("{}\n", TOKEN_SHIELD_BLOCK),
        ),
        (
            ".cursor/rules/token-shield.mdc",
            CURSOR_RULE_CONTENT.to_string(),
        ),
    ] {
        let rule_path = canon.join(rel_path);
        if rule_path.exists() {
            let existing = fs::read_to_string(&rule_path)
                .unwrap_or_default()
                .replace("\r\n", "\n");
            if existing.trim() == desired_body.trim() {
                rows.push(("up_to_date".into(), rel_path.into(), "exact_match".into()));
            } else if apply {
                fs::write(&rule_path, &desired_body)
                    .map_err(|e| format!("write {}: {}", rel_path, e))?;
                rows.push((
                    "updated".into(),
                    rel_path.into(),
                    "refreshed_dedicated_rule".into(),
                ));
            } else {
                rows.push(("outdated".into(), rel_path.into(), "would_update".into()));
            }
        } else if apply {
            if let Some(p) = rule_path.parent() {
                let _ = fs::create_dir_all(p);
            }
            fs::write(&rule_path, &desired_body)
                .map_err(|e| format!("create {}: {}", rel_path, e))?;
            rows.push((
                "created".into(),
                rel_path.into(),
                "dedicated_rule_file".into(),
            ));
        } else {
            rows.push(("missing".into(), rel_path.into(), "would_create".into()));
        }
    }

    // 3. If .mcp.json already exists, merge `fast-nav` server entry non-destructively
    let mcp_json = canon.join(".mcp.json");
    if mcp_json.exists() && mcp_json.is_file() {
        let (status, detail) = sync_project_mcp_json(&mcp_json, apply)?;
        rows.push((status, ".mcp.json".into(), detail));
    }

    let mut out = format!(
        "STATUS\tFILE\tDETAIL\t# apply={} checked={}\n",
        apply,
        rows.len()
    );
    for (st, file, det) in rows {
        out.push_str(&format!("{}\t{}\t{}\n", st, file, det));
    }
    Ok(out)
}

fn sync_marked_file(path: &Path, block: &str, apply: bool) -> Result<(String, String), String> {
    let content = fs::read_to_string(path)
        .map_err(|e| format!("read {}: {}", path.display(), e))?
        .replace("\r\n", "\n");

    if let (Some(s_idx), Some(e_idx)) = (content.find(MARKER_START), content.find(MARKER_END)) {
        if s_idx < e_idx {
            let end_full = e_idx + MARKER_END.len();
            let current = &content[s_idx..end_full];
            if current == block {
                return Ok(("up_to_date".into(), "markers_current".into()));
            }
            if !apply {
                return Ok(("outdated".into(), "would_update_block".into()));
            }
            let mut updated = String::with_capacity(content.len() + block.len());
            updated.push_str(&content[..s_idx]);
            updated.push_str(block);
            updated.push_str(&content[end_full..]);
            fs::write(path, updated).map_err(|e| format!("update {}: {}", path.display(), e))?;
            return Ok(("updated".into(), "replaced_marked_block_only".into()));
        }
    }

    // Markers absent: append cleanly without modifying existing content
    if !apply {
        return Ok(("missing_markers".into(), "would_append_block".into()));
    }
    let sep = if content.ends_with("\n\n") || content.is_empty() {
        ""
    } else if content.ends_with('\n') {
        "\n"
    } else {
        "\n\n"
    };
    let appended = format!("{}{}{}\n", content, sep, block);
    fs::write(path, appended).map_err(|e| format!("append {}: {}", path.display(), e))?;
    Ok(("injected".into(), "appended_preserving_existing".into()))
}

fn sync_project_mcp_json(path: &Path, apply: bool) -> Result<(String, String), String> {
    let raw = fs::read_to_string(path).map_err(|e| format!("read .mcp.json: {}", e))?;
    let mut val: Value = match serde_json::from_str(&raw) {
        Ok(v) => v,
        Err(_) => return Ok(("skipped".into(), "invalid_json_untouched".into())),
    };
    let Some(obj) = val.as_object_mut() else {
        return Ok(("skipped".into(), "non_object_json_untouched".into()));
    };
    let has_entry = obj
        .get("mcpServers")
        .and_then(|m| m.as_object())
        .map(|m| m.contains_key("fast-nav"))
        .unwrap_or(false);
    if has_entry {
        return Ok(("up_to_date".into(), "fast-nav_present".into()));
    }
    if !apply {
        return Ok(("missing_server".into(), "would_register_fast-nav".into()));
    }
    let cmd = std::env::current_exe()
        .ok()
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_else(|| "fast-nav-mcp".to_string());
    let servers = obj
        .entry("mcpServers".to_string())
        .or_insert_with(|| json!({}));
    if let Some(map) = servers.as_object_mut() {
        map.insert(
            "fast-nav".to_string(),
            json!({
                "command": cmd,
                "args": []
            }),
        );
    }
    let pretty = serde_json::to_string_pretty(&val).map_err(|e| e.to_string())?;
    fs::write(path, format!("{}\n", pretty)).map_err(|e| format!("write .mcp.json: {}", e))?;
    Ok(("updated".into(), "merged_fast-nav_server".into()))
}
