# Reproducing FastNavMCP Benchmarks

This guide explains how to run the reproducible benchmark suite (`benchmarks/run_benchmarks.py`) on Windows, macOS, or Linux to verify latency, token footprint, hybrid recall, and fail-open invariants directly on your own hardware.

## Prerequisites

- **Rust release binary** built from the repository root:
  ```bash
  cargo build --release
  ```
- **Python 3.11+** (zero mandatory third-party packages).
- **Optional (recommended for exact token counts)**:
  ```bash
  pip install tiktoken
  ```
  When `tiktoken` is installed, the harness computes exact `o200k_base` and `cl100k_base` token counts (`tokenizer_mode: "tiktoken"`). If absent, it falls back cleanly to `UTF-8 bytes.div_ceil(4)` (`tokenizer_mode: "fallback_bytes_div_ceil_4"`).
- **Optional CLI baselines**: `rg` (ripgrep), `fd` / `fdfind`, `rtk`, and `git`. Any missing optional tool is automatically recorded as `"available": false` without failing the run.

## Quickstart (Self-Contained on This Repo)

Any contributor or visitor can benchmark the local `FastNavMCP` clone with a single command:

```bash
python3 benchmarks/run_benchmarks.py --preset self --json-out benchmarks/results.json --md-out benchmarks/RESULTS.md
```

On Windows PowerShell:

```powershell
python benchmarks\run_benchmarks.py --preset self --json-out benchmarks\results.json --md-out benchmarks\RESULTS.md
```

## Multi-Repository Suite (Real Workspaces)

Pass arbitrary local repositories with `--targets Name=Path` (you can also pin a specific `symbol_refs` target per repo via `--symbol Name=Symbol`):

### Windows (PowerShell)

```powershell
python benchmarks\run_benchmarks.py `
  --targets `
    "FastNavMCP=." `
    "OtherRepo=..\OtherRepo" `
  --symbol "FastNavMCP=ensure_project_optimized" `
  --warmup 3 --runs 15 --cold-runs 10 `
  --json-out benchmarks\results.json `
  --md-out benchmarks\RESULTS.md
```

### macOS / Linux (Bash)

```bash
python3 benchmarks/run_benchmarks.py \
  --targets \
    "FastNavMCP=$(pwd)" \
    "OtherRepo=/path/to/other-repo" \
  --symbol "FastNavMCP=ensure_project_optimized" \
  --warmup 3 --runs 15 --cold-runs 10 \
  --json-out benchmarks/results.json \
  --md-out benchmarks/RESULTS.md
```

### Useful CLI Options

| Flag | Default | Purpose |
| --- | --- | --- |
| `--preset self` | `self` (if no `--targets`) | Benchmarks the current `FastNavMCP` clone autonomously |
| `--targets Name=Path ...` | `[]` | One or more repositories to benchmark |
| `--symbol Repo=Sym` | auto-selected | Overrides the symbol used for `symbol_refs` hybrid recall |
| `--binary <path>` | auto-detected | Explicit path to `fast-nav-mcp` / `fast-nav-mcp.exe` |
| `--warmup <N>` | `3` | Untimed warmup iterations before recording samples |
| `--runs <N>` | `15` | Measured warm iterations per benchmark |
| `--cold-runs <N>` | same as `--runs` | Measured isolated cold-cache iterations for `repo_map` |
| `--json-out <path>` | `benchmarks/results.json` | Full structured JSON report |
| `--md-out <path>` | `benchmarks/RESULTS.md` | Human-readable Markdown summary tables |

## Measurement Methodology

1. **High-Resolution Timing**: Every operation is timed with `time.perf_counter_ns()` and summarized with **min, p50 (median), mean, p95, and max** in milliseconds.
2. **Strict Cache Isolation (Zero Pollution)**:
   - Every `cold` `repo_map` iteration runs against a brand-new temporary directory injected via `LOCALAPPDATA` (Windows), `XDG_CACHE_HOME` (Linux/macOS), and `HOME` (macOS), measuring true first-index latency and SQLite WAL (`.db` + `-wal` + `-shm`) disk size without touching your global user cache.
   - Warm benchmarks reuse a dedicated temporary cache per repo, removed cleanly after the MCP process exits.
3. **End-to-End LLM Payload Accounting**:
   - Measures both the exact text payload returned to the model **and** the full JSON-RPC 2.0 wire response, alongside the fixed MCP schema footprint from `tools/list`.
4. **Non-Destructive Execution**:
   - Target repositories are never modified. `ensure_project_optimized(apply=true)` runs exclusively in isolated temporary directories, while real repos only receive read-only checks (`apply=false`).

## Benchmark Dimensions Covered

| # | Dimension | What Is Measured |
| --- | --- | --- |
| **a** | **MCP Boot & Schema Footprint** | Cold process spawn + `initialize` RTT, warm `tools/list` RTT, exact schema bytes & tokens (`o200k_base` / `cl100k_base`). |
| **b** | **Multi-Repo Indexing & `repo_map`** | Cold vs warm `repo_map(max_tokens=1024)`, indexed vs shown files, SQLite WAL size (KB), cold throughput (`files/sec`), warm speedup. |
| **c** | **File & Symbol Targeting (`locate`) vs Baselines** | `locate(mode="files")` vs `fd` vs Windows PowerShell `Get-ChildItem -Recurse` / Python `os.walk`; `locate` (`symbol`, `trigram`, `regex`, `auto`) vs naive agent `grep-top-3` (`rg -n` + reading top 3 matched files in full) vs `read-all`. |
| **d** | **`read_slice` Surgical Slicing** | Auto-selected large file (`>200` lines): `read_slice(symbol)` and `read_slice(start_line..end_line)` vs full-file read; plus small file (`<=120` lines) verifying `auto-full` (`[full<=120L]`). |
| **e** | **`symbol_refs` Hybrid Recall** | AST definitions (`DEFS`), `ast+text` refs, `ast`-only refs, and `text`-only refs (comments, strings, docs, XAML) captured beyond pure AST, plus latency. |
| **f** | **`git_focus` vs Raw `git`** | `git_focus(root)` vs sequential `git status` + `git diff` + `git log -n 5` on `.git` repositories (latency & token savings). |
| **g** | **Cross-Agent Token Shield Layers** | `TOKEN_SHIELD.md` static KV-cache prefix (tokens, repeated `sha256` stability, zero dynamic markers), real subprocess latency & behavior of `claude_pretool_optimizer.py` (`SessionStart`, `PreToolUse` simple rewrite & complex piped fail-open), `rtk` CLI compression (`git log -n 20`, `git status`, `ls`) + empirical fail-open verification on a failing git command, and `ensure_project_optimized` cold/warm speed & idempotency. |

### Windows `rtk` Safety Note

On Windows, `rtk tree`, `rtk find`, and `rtk wc` can collide with built-in OS utilities (`tree.com`, `find.exe`). The harness intentionally excludes those three subcommands and only benchmarks safe invocations (`rtk git log -n 20`, `rtk git status`, `rtk ls`) plus an empirical fail-open error test (`git rev-parse --verify <nonexistent>`) confirming that non-zero exit codes and diagnostic error output are never swallowed.

## Updating `README.md` Numbers

After running the suite on your target repositories:

1. Inspect `benchmarks/RESULTS.md` and `benchmarks/results.json`.
2. Verify `meta.tokenizer_mode` (`tiktoken` recommended before publishing release numbers) and check that `fail_open_passed`, `sha256_identical`, `zero_dynamic_markers`, and `idempotent_second_call` are all `true`.
3. Copy only the measured figures from `benchmarks/RESULTS.md` into `README.md` together with the recorded hardware/OS metadata.
