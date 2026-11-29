---
name: fast-nav
description: Ultra-fast local code navigation and token shield using FastNavMCP (Tree-sitter + PageRank repo_map, SQLite FTS5 trigram locate, batch read_slice, AST+trigram symbol_refs, git_focus, RTK fail-open). Use before grep or full-file reads on any code repository.
---

# FastNav & Token Shield Skill

## Workflow (Follow in Order)
1. **Orient (<50ms)**: Call `git_focus(root)` and `repo_map(root, focus_files?, max_tokens=1024)` to identify hot files and PageRank-ranked symbols.
2. **Locate (<15ms)**: Call `locate(root, query, mode="auto")` (or explicit `symbol`, `trigram`, `files`, `regex`, optional `glob`).
3. **Slice-Read**: Batch all needed symbols or line ranges in one `read_slice(root?, targets)` call. Files `<=120` lines auto-return full; never dump files `>150` lines blindly.
4. **Safe Refactor**: Before renaming or changing signatures, call `symbol_refs(root, symbol)` so AST calls plus comments, strings, and XAML references are all covered.
5. **Project Hygiene**: On a new repository missing `TOKEN_SHIELD_START`, call `ensure_project_optimized(root, apply=true)` once.

## Fallbacks & CLI Discipline
- If `fast-nav` MCP is unavailable, use `rg` (ripgrep), `fd`, and `sg` (ast-grep) with bounded line ranges.
- Use `rtk` for verbose success logs (`git status/diff/log`, `dotnet test`, `pytest`, `cargo test`), strictly **fail-open**: never suppress stderr, compiler diagnostics, stack traces, or non-zero exit output.
- Delegate broad multi-file exploration to isolated subagents returning concise file/line/symbol findings.
- For large repetitive edits across many hunks, write and run a deterministic Python/AST transform script.
- Keep prose terse and factual (caveman style); keep code, paths, and error outputs intact.

## On-Demand Reference
- Read `references/BENCHMARKS_2026.md` only when asked for architectural rationale or benchmark citations.
