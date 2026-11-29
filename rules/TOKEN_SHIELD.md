<!-- TOKEN_SHIELD_START -->
## Token Shield & FastNav Protocol (Static)

### 1. File Targeting (MCP First)
- Start any repo task with `git_focus(root)` and `repo_map(root, focus_files?, max_tokens=1024)`.
- Locate files, symbols, or literals with `locate(root, query, mode="auto"|"symbol"|"trigram"|"files"|"regex")`.
- Read code in batches via `read_slice(targets)` (AST symbol or line range; auto-reads files <=120 lines).
- Fallback only if MCP unavailable: `rg` / `fd` / `ast-grep` (`sg`). Never dump files >150 lines without a target.

### 2. Token Shield & Precision
- Before any rename or refactor, run `symbol_refs(root, symbol)` (AST + trigram catches comments, strings, XAML).
- Isolate noisy multi-file exploration, search, or test-log triage in subagents; return compact summaries only.
- Apply surgical edits; for repetitive multi-hunk refactors across files, run a deterministic Python/AST script.
- Wrap verbose CLI checks (`git status/diff/log/show`, `gh`, `dotnet build/test`, `cargo test/clippy/build`, `pytest`, `ruff`, `mypy`) with `rtk` fail-open.
- Fail-open invariant: never hide, summarize away, or truncate stderr, compiler errors, stack traces, or exit != 0 output.
- Prose style: Caveman-concise, zero filler, direct facts; keep code, identifiers, paths, and error text verbatim.

### 3. Project Auto-Optimization
- If a workspace contains source code and lacks `TOKEN_SHIELD_START` in project rules, call `ensure_project_optimized(root, apply=true)` once.
<!-- TOKEN_SHIELD_END -->
