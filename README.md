<div align="center">

# FastNavMCP

**Ultra-fast, cross-platform local MCP server + Cross-Agent Token Shield for surgical, token-minimal code navigation.**

[![CI](https://img.shields.io/github/actions/workflow/status/toskaman/fast-nav-mcp/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/toskaman/fast-nav-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)
[![Rust](https://img.shields.io/badge/rust-2021-orange?style=flat-square&logo=rust)](Cargo.toml)
[![MCP](https://img.shields.io/badge/MCP-2025--03--26-purple?style=flat-square)](https://modelcontextprotocol.io/)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey?style=flat-square)](#one-command-installation)
[![Benchmarks: Verified](https://img.shields.io/badge/benchmarks-verified%20(tiktoken)-brightgreen?style=flat-square)](#benchmarks-at-a-glance)

*Tree-sitter AST · PageRank RepoMap · SQLite FTS5 Trigram · BLAKE3 Incremental Cache · KV-Cache Static Prefix · Fail-Open RTK Shield*

</div>

---

## Benchmarks at a Glance

Every number below is **measured directly** with [`benchmarks/run_benchmarks.py`](benchmarks/run_benchmarks.py) using exact `tiktoken` (`o200k_base` / `cl100k_base`) tokenization across four real codebases (`FastNavMCP`, `GeminiNeonBridge`, `Insecam`, `DiscordPlus`) — zero synthetic estimates or extrapolations.

> **Benchmark Environment** (`2026-11-29T02:54:58Z`): `Windows 10` (`win32`) · `AMD64 Family 25 Model 33 Stepping 2, AuthenticAMD (16 logical cores)` · Python `3.14.4` · `fast-nav-mcp` `0.1.0` · `tiktoken` · `warmup=3`, `warm runs=15`, `cold runs=10` · CLI baselines present: `rg`, `fd`, `rtk`, `git`.

### Key Performance Indicators (7 Measured Dimensions)

| # | Dimension | Measured Highlight | Exact Evidence (`o200k_base` unless noted) |
| --- | --- | --- | --- |
| **1** | **MCP Boot & Schema** | **539 tok** in **0.04 ms** (`tools/list`) | Cold `initialize`: **2.59 ms** p50 (p95 `2.80 ms`); warm `tools/list` (6 tools): **0.04 ms** p50 (`539` `o200k` / `510` `cl100k`, `2381 B`; full JSON-RPC `555` / `525` tok, `2425 B`). |
| **2** | **`repo_map` Cold -> Warm** | **30.5x** speedup on **1,257 files** | `Insecam` (`1,257` files, `5,230` symbols): `2232.92 ms` cold -> **73.21 ms** warm p50 (`43780.0 KB` SQLite WAL DB, `1043` tok). Up to `1622 files/s` cold indexing on `DiscordPlus`. |
| **3** | **`locate` Targeting** | **-92.7% to -99.3%** vs `grep-top-3` | **-99.0% to -100.0%** vs `read-all` (`Insecam`: `898` tok vs `87,442` `grep-top-3` / `12,790,617` `read-all`; `FastNavMCP`: `736` tok in `4.02 ms`). |
| **4** | **`read_slice` Slicing** | **-93.7% to -97.2%** via AST symbol | Line-range slices save **-94.4% to -96.9%** in `0.08 ms`–`0.12 ms` p50; small files (`<=120L`) auto-read in full (`tag=True`, `0.07 ms`–`0.10 ms`). |
| **5** | **`symbol_refs` Hybrid Recall** | **+158.3% to +170.0%** extra recall | Captures comments, strings, docs, and **17** XAML/text bindings on `Insecam` (`HasMultipleStreams`) where pure AST finds **0** references (`43.12 ms` p50). |
| **6** | **`git_focus` Context** | **-68.3%** tokens on dirty repo | `DiscordPlus` (unstaged diff): `464` vs `1466` tok (`87.22 ms` p50); `FastNavMCP` (clean tree): `-33.1%` (`103` vs `154` tok, `75.43 ms` p50). |
| **7** | **Token Shield & RTK** | **20 lines / 372 tok** static prefix | `SHA-256` stable (`0945f72dfdb18329...`), zero dynamic markers; `rtk` saves **-35.4%** (`git status`), **-67.2%** (`git log -n 20`), **-92.2%** (`ls`) with verified fail-open (`rc=128` preserved); `ensure_project_optimized`: **1.14 ms** cold `apply=true` (idempotent). |

### Token Savings Across Operations

```mermaid
xychart-beta
    title "Measured Token Reduction vs Baseline (%)"
    x-axis ["locate GeminiNeonBridge", "locate Insecam", "read_slice FastNavMCP", "read_slice Insecam", "rtk ls", "git_focus DiscordPlus", "rtk git log"]
    y-axis "Token Savings (%)" 0 --> 100
    bar [99.3, 99.0, 97.2, 96.7, 92.2, 68.3, 67.2]
```

### Warm `repo_map` Latency Scaling

```mermaid
xychart-beta
    title "Warm repo_map Median Latency by Repository Scale (ms)"
    x-axis ["GeminiNeonBridge 18 files", "FastNavMCP 26 files", "DiscordPlus 687 files", "Insecam 1257 files"]
    y-axis "Latency p50 (ms)" 0 --> 80
    bar [21.48, 23.93, 51.02, 73.21]
```

### Multi-Repository Detailed Breakdown

| Repo | Files / Symbols | `repo_map` Cold -> Warm p50 (Speedup) | SQLite WAL DB | `locate(auto)` vs `grep-top-3` / `read-all` | `read_slice(symbol)` Savings (p50) | `symbol_refs` Extra Recall (p50) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | 26 / 191 | 87.79 -> **23.93 ms** (3.67x) | 696.0 KB | **-92.7%** / **-99.0%** (4.02 ms) | **-97.2%** (6.68 ms) | **+158.3%** (4.58 ms) |
| `GeminiNeonBridge` | 18 / 386 | 106.03 -> **21.48 ms** (4.94x) | 1004.0 KB | **-99.3%** / **-99.8%** (3.03 ms) | **-93.7%** (8.64 ms) | **+170.0%** (3.70 ms) |
| `DiscordPlus` | 687 / 2112 | 423.42 -> **51.02 ms** (8.3x) | 6384.0 KB | **-98.0%** / **-99.9%** (25.75 ms) | **-95.2%** (5.25 ms) | +0.0% (28.78 ms) |
| `Insecam` | 1257 / 5230 | 2232.92 -> **73.21 ms** (30.5x) | 43780.0 KB | **-99.0%** / **-100.0%** (50.82 ms) | **-96.7%** (19.08 ms) | **17 text-only vs 0 AST** (43.12 ms) |

- **Full benchmark tables:** [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md)
- **Raw machine-readable dataset:** [`benchmarks/results.json`](benchmarks/results.json)
- **Methodology & reproduction guide:** [`benchmarks/REPRODUCING.md`](benchmarks/REPRODUCING.md)

#### Reproduce on Your Machine

Self-contained benchmark on this repository:

```bash
cargo build --release
python3 benchmarks/run_benchmarks.py --preset self --json-out benchmarks/results.json --md-out benchmarks/RESULTS.md
```

Multi-repository suite across local workspaces:

```bash
python3 benchmarks/run_benchmarks.py \
  --targets "FastNavMCP=." "OtherRepo=../OtherRepo" \
  --symbol "FastNavMCP=ensure_project_optimized" \
  --warmup 3 --runs 15 --cold-runs 10 \
  --json-out benchmarks/results.json \
  --md-out benchmarks/RESULTS.md
```

---

## Why FastNavMCP?

AI coding agents lose massive portions of their context budget to full-file reads, brute-force grep loops, verbose CLI logs, and dynamic rule preambles that invalidate prompt KV-caches.

**FastNavMCP** solves all three bottlenecks with a single native Rust binary and a zero-dependency Python 3.11+ synchronizer:

1. **Sub-100 ms Repo Understanding:** Incremental Tree-sitter parsing, BLAKE3 file hashing, and cross-file PageRank condense a 1,257-file repository (`5,230` symbols) into a token-budgeted skeleton (`1043` `o200k` tokens) in **73.21 ms** warm.
2. **Surgical Navigation & Hybrid Recall:** `locate` cuts search token usage by **-92.7% to -99.3%** vs naive `grep-top-3`, `read_slice` trims large-file reads by **-93.7% to -97.2%** while auto-returning files `<=120` lines in one round-trip, and `symbol_refs` pairs AST graphs with SQLite FTS5 trigrams to catch comments, strings, and XAML bindings invisible to pure AST parsers.
3. **Cross-Agent Token Shield:** One command registers the MCP server, injects a **20-line / 372-token** 100% static KV-cache-safe rule block, syncs skills, and installs fail-open `rtk` hooks across **8 AI coding clients** without overwriting existing user rules.

---

## 3-Layer Architecture

```mermaid
flowchart TB
    subgraph L1["Layer 1 — Static KV-Cache Prefix & Progressive Disclosure"]
        TS["TOKEN_SHIELD.md<br/>100% static rules · 20 lines · 372 tok"]
        SK["skills/fast-nav/SKILL.md<br/>Compact routing + on-demand benchmarks"]
    end

    subgraph L2["Layer 2 — FastNavMCP Native Rust Server (stdio JSON-RPC)"]
        GF["git_focus"]
        RM["repo_map<br/>Tree-sitter + PageRank"]
        LO["locate<br/>AST / FTS5 Trigram / Regex"]
        RS["read_slice<br/>Batch AST & line slicer"]
        SR["symbol_refs<br/>AST + Trigram hybrid"]
        EP["ensure_project_optimized<br/>Idempotent rule injector"]
        IDX[("SQLite WAL + FTS5 Trigram<br/>BLAKE3 Incremental Cache<br/>OS-Native Cache Dir")]
        RM & LO & SR <--> IDX
    end

    subgraph L3["Layer 3 — Fail-Open CLI Shield & Auto-Provisioning"]
        HK["~/.claude/hooks/claude_pretool_optimizer.py<br/>Standalone · UTF-8 safe · Fail-open"]
        SS["SessionStart Hook<br/>Auto-provisions new repos<br/>(FASTNAV_AUTO_PROVISION=0 to opt out)"]
        PT["PreToolUse (Bash) Hook<br/>Wraps safe git/test cmds with rtk<br/>Never hides stderr or exit != 0"]
        HK --> SS & PT
    end

    L1 -->|"Guides tool priority<br/>preserves prompt cache"| L2
    L2 <-->|"8 AI Clients<br/>(MCP JSON / TOML / OpenCode)"| L3
```

---

## One-Command Installation

### Prerequisites

- **Rust & Cargo** (`https://rustup.rs/`) for compiling the native `fast-nav-mcp` release binary (`--locked`).
- **Python 3.11+** (standard library only — zero mandatory third-party packages; `pip install tiktoken` is optional for exact benchmark tokenization).

### Windows (PowerShell)

Builds `target/release/fast-nav-mcp.exe` (`--locked`), temporarily bypasses 32-bit MinGW segments on `PATH` if present, safely rotates an active locked `.exe` to `.old` during upgrades, syncs agents, and runs verification:

```powershell
.\install.ps1
```

Optional flags supported by [`install.ps1`](install.ps1):

| Flag | Effect |
| --- | --- |
| `-InstallCliTools` | Installs companion CLI tools (`ripgrep`, `fd`, `ast-grep`, `rtk`) via Scoop or Cargo. |
| `-OnlyInstalled` | Only configures AI clients already detected on the machine. |
| `-ScanRoots "../projects","../workspace"` | Discovers and idempotently optimizes all code projects under the given directories. |

Example with flags:

```powershell
.\install.ps1 -InstallCliTools -OnlyInstalled
.\install.ps1 -ScanRoots "../projects"
```

### macOS / Linux (POSIX `sh`)

Builds the release binary (`--locked`), atomically installs it to `~/.local/bin/fast-nav-mcp`, synchronizes installed AI clients (`--only-installed` by default), and verifies the deployment:

```bash
./install.sh
```

Optional flag supported by [`install.sh`](install.sh):

| Flag | Effect |
| --- | --- |
| `--all-agents` | Initializes MCP configs, rules, and skills for all 8 supported agent paths even if not yet installed. |

```bash
./install.sh --all-agents
```

### Direct Synchronizer CLI (`scripts/sync_agents.py`)

For dry-runs, verification, or targeted project provisioning without rebuilding:

```bash
# Preview changes without writing
python3 scripts/sync_agents.py --dry-run --only-installed

# Apply changes with automatic .bak backups
python3 scripts/sync_agents.py --apply --only-installed

# Verify all configs, rules, skills, and hooks are clean & synced
python3 scripts/sync_agents.py --verify --only-installed

# Optimize specific repositories or scan workspace roots only
python3 scripts/sync_agents.py --apply --projects-only --project ./my-repo --scan-roots ./workspace
```

---

## Cross-Agent Sync (8 AI Clients)

[`scripts/sync_agents.py`](scripts/sync_agents.py) automatically detects the compiled binary (`target/release`, `~/.local/bin`, or `PATH`), respects `$XDG_CONFIG_HOME`, `$CODEX_HOME`, `$GEMINI_CLI_HOME`, and OS-native Claude Desktop locations, creates `.bak` backups before every edit, and writes atomically via temporary files.

| AI Client | MCP Registration | Global Rules (`TOKEN_SHIELD`) | Skills & Hooks |
| --- | --- | --- | --- |
| **Antigravity** | `$GEMINI_CLI_HOME/config/mcp_config.json` & `$GEMINI_CLI_HOME/antigravity/mcp_config.json` | `$GEMINI_CLI_HOME/config/rules/token-shield.md` (dedicated) | `$GEMINI_CLI_HOME/config/skills/fast-nav` |
| **Claude Code** | `~/.claude.json` (`mcpServers.fast-nav`) | `~/.claude/CLAUDE.md` (prepended for KV-cache prefix) | `~/.claude/skills/fast-nav` + standalone `~/.claude/hooks/claude_pretool_optimizer.py` (`SessionStart` & `PreToolUse` in `~/.claude/settings.json`) |
| **Claude Desktop** | Windows: `%APPDATA%/Claude/claude_desktop_config.json`<br>macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`<br>Linux: `$XDG_CONFIG_HOME/Claude/claude_desktop_config.json` | — | — |
| **OpenAI Codex** | `$CODEX_HOME/config.toml` (`[mcp_servers.fast-nav]`, comment-preserving & validated with `tomllib`) | `$CODEX_HOME/AGENTS.md` (appended) | `$CODEX_HOME/skills/fast-nav` |
| **OpenCode** | `$XDG_CONFIG_HOME/opencode/opencode.json` (native `"mcp"` schema: `type: "local"`, `command: [binary]`, `enabled: true`) | `$XDG_CONFIG_HOME/opencode/AGENTS.md` (appended) | `$XDG_CONFIG_HOME/opencode/skills/fast-nav` (+ `permission.skill["fast-nav"] = "allow"` when present) |
| **Cursor** | `~/.cursor/mcp.json` (`mcpServers.fast-nav`) | Project `.cursor/rules/token-shield.mdc` (`alwaysApply: true`) | — |
| **Gemini CLI** | `$GEMINI_CLI_HOME/settings.json` (`mcpServers.fast-nav`) | `$GEMINI_CLI_HOME/GEMINI.md` (appended) | — |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` (`mcpServers.fast-nav`) | `~/.codeium/windsurf/memories/global_rules.md` (appended) | — |

In addition, shared skills sync to `~/.agents/skills/fast-nav`, and per-project optimization idempotently manages `AGENTS.md` / `.agents/AGENTS.md`, `CLAUDE.md` (if present), `GEMINI.md` (if present), `.agents/rules/token-shield.md`, `.cursor/rules/token-shield.mdc`, and `.mcp.json` (if present).

---

## MCP Tool Reference (6 Tools, 539 Tokens)

Implemented in [`src/mcp.rs`](src/mcp.rs) over stdio JSON-RPC 2.0 (`initialize`, `ping`, `tools/list`, `resources/list`, `prompts/list`, `tools/call`). Negotiates `2024-*`, `2025-*`, and `2026-*` MCP protocol versions (defaulting to `2024-11-05`) and stays strictly silent on JSON-RPC notifications without an `id`.

- **Measured `tools/list` footprint:** **539** `o200k_base` / **510** `cl100k_base` tokens (`2,381` bytes) for the tool array; **555** / **525** tokens (`2,425` bytes) for the full JSON-RPC envelope; **0.04 ms** warm p50.

| Tool | Required Params | Optional Params (Defaults) | Purpose |
| --- | --- | --- | --- |
| `repo_map` | `root` | `focus_files` (`string[]`), `max_tokens` (`1024`) | PageRank-ranked symbol map biased on `focus_files` and git dirty files within the token budget. |
| `locate` | `root`, `query` | `mode` (`"auto"` \| `"symbol"` \| `"trigram"` \| `"files"` \| `"regex"`), `glob`, `limit` (`25`) | Fast TSV search across AST symbols, SQLite FTS5 trigrams, file paths, or parallel regex. |
| `read_slice` | `targets` (`[{ path, start_line?, end_line?, symbol?, context_lines? }]`) | `root` | Batch-reads code by AST symbol or line range; automatically returns the full file when `<=120` lines. |
| `symbol_refs` | `root`, `symbol` | `limit` (`30`) | Combines AST definitions/references with an FTS5 trigram cross-check to catch comments, strings, docs, and XAML bindings. |
| `git_focus` | `root` | — | Compact git status, diff stat, recent commits, and hot files in one call. |
| `ensure_project_optimized` | `root` | `apply` (`true`) | Idempotently checks (`apply=false`) or installs (`apply=true`) `TOKEN_SHIELD` markers without overwriting existing project rules. |

---

## Token Shield Mechanics & Fail-Open Invariants

### 1. Static KV-Cache Prefix (`rules/TOKEN_SHIELD.md`)

Prompt KV-caches break whenever timestamps, absolute paths, or session IDs are injected into system or rule prefixes. [`rules/TOKEN_SHIELD.md`](rules/TOKEN_SHIELD.md) is engineered as an immutable, marker-bounded block (`<!-- TOKEN_SHIELD_START -->` ... `<!-- TOKEN_SHIELD_END -->`):

- **Size:** `20` lines (budget cap `<= 45`), **372** `o200k_base` / **370** `cl100k_base` tokens (`1,463` bytes).
- **Determinism:** Zero dynamic markers; identical `SHA-256` across calls (`0945f72dfdb18329...`).
- **Non-destructive sync:** Prepended into `~/.claude/CLAUDE.md` and project `CLAUDE.md` to preserve cache prefixes, while leaving all user-authored rules outside the markers untouched.
- **Speed:** `ensure_project_optimized` completes a cold `apply=true` in **1.14 ms** p50 (p95 `1.27 ms`, `preserved=True`, `idempotent=True`) and a warm dry-run (`apply=false`) in **0.23 ms** p50 (p95 `0.29 ms`).

### 2. Standalone Claude Code Hooks & Fail-Open Guarantees

`sync_agents.py` copies `scripts/claude_pretool_optimizer.py` into `~/.claude/hooks/` so the hook remains standalone even if the repo moves:

- **`SessionStart` hook (`85.64 ms` p50, p95 `87.29 ms`):** Auto-provisions new source repositories once (set `FASTNAV_AUTO_PROVISION=0` to opt out).
- **`PreToolUse` (`Bash`) hook:** Rewrites simple verbose commands (`git status` -> `rtk git status`, `91.97 ms` p50) while **failing open** on piped or compound commands (`git status | grep modified` -> `ignored_fail_open=True`, `86.09 ms` p50).
- **`rtk` CLI Compression & Empirical Fail-Open:**
  - `rtk git log -n 20` vs `git log -n 20`: `520` vs `1585` tok (**-67.2%**)
  - `rtk git status` vs `git status`: `186` vs `288` tok (**-35.4%**)
  - `rtk ls` vs `cmd /c dir /a`: `38` vs `488` tok (**-92.2%**)
  - **Fail-open invariant verified:** Never hides, truncates, or summarizes away `stderr`, compiler errors, stack traces, or non-zero exit codes. Tested empirically on `git rev-parse --verify __fastnav_nonexistent_ref_failopen_check__`: `raw_rc=128`, `rtk_rc=128`, `exit_code_preserved=True`, `error_output_preserved=True`, `fail_open_passed=True`.
  - **Windows collision safeguard:** Explicitly skips `rtk tree`, `rtk find`, and `rtk wc` to avoid clashes with built-in OS utilities (`tree.com`, `find.exe`).

---

## Build, Test & Contributing

### Building & Verifying Locally

```bash
# Build release binary with locked dependencies
cargo build --release --locked

# Run Rust test suite
cargo test

# Inspect version and compact MCP schema stats
./target/release/fast-nav-mcp --version
./target/release/fast-nav-mcp --schema-stats

# Dry-run and verify cross-agent configuration sync
python3 scripts/sync_agents.py --dry-run --only-installed
python3 scripts/sync_agents.py --verify --only-installed
```

### Contributing

Contributions are welcome via pull requests on [`github.com/toskaman/fast-nav-mcp`](https://github.com/toskaman/fast-nav-mcp):

1. Keep [`rules/TOKEN_SHIELD.md`](rules/TOKEN_SHIELD.md) **100% static** (no timestamps, hostnames, or machine paths) and within the `<= 45` line cap.
2. Preserve all fail-open invariants: never swallow `stderr` or non-zero exit codes in hooks or CLI wrappers.
3. Before updating any performance claim in `README.md`, run `benchmarks/run_benchmarks.py` with `tiktoken` installed and verify `fail_open_passed`, `sha256_identical`, `zero_dynamic_markers`, and `idempotent_second_call` in `benchmarks/results.json`.

---

## License

Licensed under the [MIT License](LICENSE).
