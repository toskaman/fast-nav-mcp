<div align="center">

# FastNavMCP

**Stop your AI coding agent from reading 10,000 lines just to edit one function.**

An ultra-fast, local Rust MCP server + Cross-Agent Token Shield for surgical, token-minimal code navigation across **10 AI coding clients**.

[![CI](https://img.shields.io/github/actions/workflow/status/toskaman/fast-nav-mcp/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/toskaman/fast-nav-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)
[![Rust](https://img.shields.io/badge/rust-2021-orange?style=flat-square&logo=rust)](Cargo.toml)
[![MCP](https://img.shields.io/badge/MCP-2025--03--26%20%2B%20ToolAnnotations-purple?style=flat-square)](https://modelcontextprotocol.io/)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey?style=flat-square)](#one-command-installation)
[![Clients: 10 AI Agents](https://img.shields.io/badge/AI%20clients-10%20supported-teal?style=flat-square)](#cross-agent-sync-10-ai-clients)
[![Benchmarks: Verified](https://img.shields.io/badge/benchmarks-verified%20(tiktoken)-brightgreen?style=flat-square)](#benchmarks-at-a-glance)

*Tree-sitter AST (Rust / C# / XAML / TS / Python) · WalkParallel · Contentless-Delete FTS5 Trigram · Session SQLite Cache · PageRank RepoMap · Parallel `git_focus` · MCP ToolAnnotations · Fail-Open RTK Shield*

[Without vs With](#without-vs-with-fastnavmcp) · [Benchmarks](#benchmarks-at-a-glance) · [Architecture](#3-layer-architecture) · [Install in 1 Command](#one-command-installation) · [10 Supported Clients](#cross-agent-sync-10-ai-clients) · [MCP Tools](#mcp-tool-reference-6-tools-584-tokens)

</div>

---

## What FastNavMCP Does (in 15 Seconds)

AI coding agents waste most of their context window (and your latency & API bill) on brute-force `grep` loops, full-file reads, noisy `git` / test logs, and dynamic rule preambles that bust prompt KV-caches.

**FastNavMCP** fixes all of that with a single native Rust binary + zero-dependency Python 3.11+ syncer:
- **Map before reading (`repo_map`)** - Ranks key symbols with Tree-sitter AST + PageRank inside a tight `~1,024`-token budget instead of scanning whole repositories.
- **Pinpoint in < 1–4 ms (`locate`)** - Searches AST symbols, SQLite FTS5 trigrams, file paths, or parallel regex in one compact TSV call.
- **Slice exact code (`read_slice`)** - Batch-reads only the target function/class or line range (auto-reads full files only when `<= 120` lines).
- **Zero refactor blind spots (`symbol_refs`)** - Pairs Tree-sitter AST with FTS5 trigrams so comments, string literals, docs, and XAML bindings are never missed.
- **Compress Git & CLI noise safely (`git_focus` + `Token Shield`)** - Runs parallel git context faster than sequential `git`, injects a 100% static KV-cache-safe rule prefix, and wraps read-only CLI checks with fail-open `rtk` hooks (errors and exit codes always pass through verbatim).

---

## Without vs With FastNavMCP

Measured directly with [`benchmarks/run_benchmarks.py`](benchmarks/run_benchmarks.py) (`tiktoken` `o200k_base`) across 4 real codebases (`18`–`748` files), zero estimates or extrapolations.

| Everyday Agent Task | ❌ Without FastNavMCP | ✅ With FastNavMCP | Measured Impact |
| --- | --- | --- | --- |
| **Find a symbol in 748 files** (`Insecam`) | `87,442 tok` (`grep-top-3`, `91.02 ms`)<br>`2,829,455 tok` (`read-all`) | **`911 tok`** (`locate(auto)`, `3.94 ms`) | **-99.0%** vs grep · **-100.0%** vs read-all · **23x faster** |
| **Read a function in a 1,446-line file** (`src/indexer.rs`) | `11,079 tok` (full-file read) | **`265 tok`** (`read_slice(symbol)`, `0.28 ms`) | **-97.6% fewer tokens** (`-93.7%` to `-97.6%` across repos) |
| **Discover files in a repo** (`locate(files)`) | `13.50–14.97 ms` (`fd`)<br>`163.37–1,035.72 ms` (PowerShell) | **`0.17–0.69 ms`** p50 | **~20x–81x faster than `fd`** |
| **Get Git status + diff + recent log** (`git_focus`) | `65,213 tok` · `66.07 ms` (raw `git` on `FastNavMCP`) | **`491 tok`** · **`48.75 ms`** | **-99.2% tokens** · **faster than raw `git`** |
| **Find all refs before renaming** (`symbol_refs`) | Pure AST misses comments, strings & XAML | **+13.3% to +450.0%** extra refs in `0.68–2.39 ms` | Catches XAML/doc/string hits (`+27` on `FastNavMCP`, `+2` XAML on `Insecam`) |
| **Re-orient on a warm codebase** (`repo_map`) | Cold re-scan (`83.82–1,078.67 ms`) | **`1.77–27.85 ms`** warm (`1,902 files/s` cold) | **Up to 47.4x faster** via `SessionCache` + SQLite WAL |
| **MCP tool schema overhead** (`tools/list`) | Bloated multi-dozen-tool schemas | **`584 tok`** total (6 tools + `ToolAnnotations`, `0.06 ms`) | **Minimal fixed context tax** |
| **CLI logs & prompt KV-cache** (`Token Shield` + `rtk`) | Verbose `git`/`ls` dumps + cache-busting timestamps | **-34.6% to -91.4%** CLI tok + **`387-tok`** static prefix | **Cache-safe** (`SHA-256` identical) · **Fail-open** (`rc=128` preserved) |

#### Token Usage: Without vs With FastNavMCP (Red = Baseline, Green = FastNavMCP)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#ef4444, #22c55e"
---
xychart-beta
    title "Token Cost Comparison in Thousands (o200k_base, Lower is Better)"
    x-axis ["locate Insecam", "git_focus FastNav", "locate Gemini", "locate Discord", "slice Insecam", "slice FastNav"]
    y-axis "Tokens (k)" 0 --> 95
    bar [87.44, 65.21, 46.09, 27.24, 13.27, 11.08]
    bar [0.91, 0.49, 0.31, 0.48, 0.45, 0.27]
```

> **Exact Token Deltas (`Without -> With`):** `locate Insecam`: `87,442 -> 911` (**-99.0%**) · `git_focus FastNavMCP`: `65,213 -> 491` (**-99.2%**) · `locate GeminiNeonBridge`: `46,091 -> 305` (**-99.3%**) · `locate DiscordPlus`: `27,241 -> 484` (**-98.2%**) · `read_slice Insecam`: `13,268 -> 445` (**-96.7%**) · `read_slice FastNavMCP`: `11,079 -> 265` (**-97.6%**).

#### Median Latency (p50): Baseline CLI vs FastNavMCP (Red = `rg`/`git`/`fd`, Green = FastNavMCP)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#ef4444, #22c55e"
---
xychart-beta
    title "Median Latency p50 in Milliseconds (Lower is Better)"
    x-axis ["locate Insecam", "git_focus FastNav", "locate Discord", "locate Gemini", "files FastNav", "files Gemini"]
    y-axis "Latency p50 (ms)" 0 --> 100
    bar [91.02, 66.07, 22.38, 18.03, 14.97, 13.82]
    bar [3.94, 48.75, 2.29, 0.81, 0.20, 0.17]
```

> **Exact Speedups (`Baseline -> FastNavMCP`):** `locate Insecam`: `91.02 -> 3.94 ms` (**23.1x faster**) · `git_focus FastNavMCP`: `66.07 -> 48.75 ms` (**1.36x faster than raw `git`**) · `locate DiscordPlus`: `22.38 -> 2.29 ms` (**9.8x faster**) · `locate GeminiNeonBridge`: `18.03 -> 0.81 ms` (**22.3x faster**) · `locate(files) FastNavMCP`: `14.97 -> 0.20 ms` (**74.9x faster than `fd`**) · `locate(files) GeminiNeonBridge`: `13.82 -> 0.17 ms` (**81.3x faster than `fd`**).

---

## Benchmarks at a Glance

Full 7-dimension breakdown (`o200k_base` / `cl100k_base`, `warmup=3`, `warm=15`, `cold=10`) across `FastNavMCP`, `GeminiNeonBridge`, `Insecam`, and `DiscordPlus`.

> **Benchmark Environment** (`2026-11-29T03:33:14Z`): `Windows 10` (`win32`) · `AMD64 Family 25 Model 33 Stepping 2, AuthenticAMD (16 logical cores)` · Python `3.14.4` · `fast-nav-mcp` `0.1.0` · `tiktoken` · `warmup=3`, `warm runs=15`, `cold runs=10` · CLI baselines present: `rg`, `fd`, `rtk`, `git`.

### Key Performance Indicators (7 Measured Dimensions)

| # | Dimension | Measured Highlight | Exact Evidence (`o200k_base` unless noted) |
| --- | --- | --- | --- |
| **1** | **MCP Boot & Schema** | **584 tok** in **0.06 ms** (`tools/list` + `annotations`) | Cold `initialize`: **2.60 ms** p50 (p95 `2.94 ms`); warm `tools/list` (6 tools with MCP 2025 `ToolAnnotations`): **0.06 ms** p50 (`584` `o200k` / `548` `cl100k`, `2,333 B`; full JSON-RPC `600` / `563` tok, `2,377 B`). |
| **2** | **`repo_map` Cold -> Warm** | **1.77 ms** (`47.38x`) & **27.85 ms** (`38.73x`) | `GeminiNeonBridge` (`18` files, `386` symbols): `83.82 ms` -> **1.77 ms** (`47.38x`). `Insecam` (`748` files, `6,725` symbols): `1078.67 ms` -> **27.85 ms** (`38.73x`, `17,515.3 KB` WAL DB, `1,103` tok). Up to **`1,902 files/s`** cold `WalkParallel` indexing on `DiscordPlus`. |
| **3** | **`locate` Targeting** | **0.17–0.69 ms** `files` · **-97.0% to -99.3%** vs `grep-top-3` | `locate(mode="files")`: **0.17–0.69 ms** p50 (vs `fd` `13.50–14.97 ms`, PowerShell `163.37–1035.72 ms`). `locate(auto)` saves **-97.0% to -99.3%** vs `grep-top-3` and **-99.7% to -100.0%** vs `read-all` (`0.68–3.94 ms` p50). |
| **4** | **`read_slice` Slicing** | **0.28–0.33 ms** · **-93.7% to -97.6%** via AST symbol | Session-cached SQLite lookup slices large files in **0.28–0.33 ms** (`symbol`) and **0.17–0.20 ms** (`range`, **-94.4% to -97.1%**); small files (`<=120L`) auto-read in full (`tag=True`, **0.14–0.17 ms**). |
| **5** | **`symbol_refs` Hybrid Recall** | **+13.3% to +450.0%** extra recall in **0.68–2.39 ms** | Full C#/XAML/TS/Python/Rust AST + `contentless_delete=1` FTS5 trigram: `Insecam` (`HasMultipleStreams`) finds **`15` `ast+text`** + **`2` XAML/text** refs (`+13.3%`) in **1.08 ms**; `FastNavMCP` reaches **+450.0%** (`6` `ast+text` + `27` `text`-only) in **0.68 ms**. |
| **6** | **Parallel `git_focus`** | **48.75–51.00 ms** (faster than raw `git`) · **-68.0% to -99.2%** tok | Beats sequential raw `git` (`65.02–66.07 ms`) on both dirty repos: `FastNavMCP` **48.75 ms** (`491` vs `65,213` tok, **-99.2%**) and `DiscordPlus` **51.00 ms** (`471` vs `1,473` tok, **-68.0%**). |
| **7** | **Token Shield, Hooks & RTK** | **20 lines / 387 tok** · Hooks **43.17–48.75 ms** | Static `TOKEN_SHIELD.md` (`387` `o200k` / `386` `cl100k`, `1,509 B`, SHA-256 `2de26b509ea1ee25...`); `-I -S` hooks **43.17–48.75 ms**; `rtk` saves **-34.6%** (`git status`), **-67.2%** (`git log -n 20`), **-91.4%** (`ls`) with verified fail-open (`rc=128`); `ensure_project_optimized`: **1.17 ms** cold `apply=true`. |

### Token Savings Across Operations

```mermaid
xychart-beta
    title "Measured Token Reduction vs Baseline (%)"
    x-axis ["locate GeminiNeonBridge", "git_focus FastNavMCP", "locate Insecam", "read_slice FastNavMCP", "read_slice Insecam", "rtk ls", "git_focus DiscordPlus", "rtk git log"]
    y-axis "Token Savings (%)" 0 --> 100
    bar [99.3, 99.2, 99.0, 97.6, 96.7, 91.4, 68.0, 67.2]
```

### Warm `repo_map` Latency Scaling

```mermaid
xychart-beta
    title "Warm repo_map Median Latency by Repository Scale (ms)"
    x-axis ["GeminiNeonBridge 18 files", "FastNavMCP 26 files", "DiscordPlus 687 files", "Insecam 748 files"]
    y-axis "Latency p50 (ms)" 0 --> 40
    bar [1.77, 22.49, 32.63, 27.85]
```

### Multi-Repository Detailed Breakdown

| Repo | Files (indexed / shown) & Symbols | `repo_map` Cold -> Warm p50 (Speedup · Cold Throughput) | SQLite WAL DB | `locate(files)` p50 (vs `fd`) | `locate(auto)` vs `grep-top-3` / `read-all` (p50) | `read_slice(symbol)` Savings (p50) | `symbol_refs` Recall (`ast+text` / `text`-only · p50) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | 26 / 8 · 228 sym | 88.99 -> **22.49 ms** (3.96x · 292 files/s) | 559.1 KB | **0.20 ms** (14.97 ms) | **-97.0%** / **-99.7%** (0.68 ms) | **-97.6%** (0.28 ms) | **+450.0%** (6 / 27 · 0.68 ms) |
| `GeminiNeonBridge` | 18 / 18 · 386 sym | 83.82 -> **1.77 ms** (47.38x · 215 files/s) | 732.1 KB | **0.17 ms** (13.82 ms) | **-99.3%** / **-99.8%** (0.81 ms) | **-93.7%** (0.31 ms) | **+170.0%** (9 / 17 · 0.70 ms) |
| `DiscordPlus` | 687 / 12 · 2,126 sym | 361.27 -> **32.63 ms** (11.07x · **1902 files/s**) | 3,311.1 KB | **0.28 ms** (13.50 ms) | **-98.2%** / **-99.9%** (2.29 ms) | **-95.2%** (0.31 ms) | +0.0% (50 / 0 · 2.39 ms) |
| `Insecam` | 748 / 10 · 6,725 sym | 1078.67 -> **27.85 ms** (38.73x · 693 files/s) | 17,515.3 KB | **0.69 ms** (13.64 ms) | **-99.0%** / **-100.0%** (3.94 ms) | **-96.7%** (0.33 ms) | **+13.3%** (**15** / **2** XAML · 1.08 ms) |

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

AI coding agents burn most of their context window on full-file reads, brute-force grep loops, verbose CLI logs, and dynamic rule preambles that bust prompt KV-caches.

**FastNavMCP** solves all three bottlenecks with a single native Rust binary and a zero-dependency Python 3.11+ synchronizer:

1. **Parallel Indexing & Session-Cached Sub-Millisecond Lookups:** `WalkParallel` scans up to **1,902 files/s** cold, stores content-free trigrams in a compact `contentless_delete=1` SQLite WAL FTS5 index, and reuses a per-repo `SessionCache` (`750 ms` TTL) so `repo_map` runs in **1.77–32.63 ms** warm, `locate(files)` in **0.17–0.69 ms**, and SQLite-backed `read_slice(symbol)` in **0.28–0.33 ms**.
2. **Full Multi-Language AST + Hybrid Recall + Parallel Git:** Complete Tree-sitter AST extraction (Rust, C#, XAML, TypeScript/TSX, Python) paired with FTS5 trigrams captures both semantic references and XAML/comment/string occurrences (`Insecam` `HasMultipleStreams`: `15` `ast+text` + `2` XAML refs in **1.08 ms**). Parallel `git_focus` runs in **48.75–51.00 ms** - faster than sequential raw `git` (`65.02–66.07 ms`) while cutting tokens by **-68.0% to -99.2%**.
3. **Cross-Agent Token Shield (10 AI Clients):** One command deploys the binary to `~/.local/bin`, registers the MCP server with MCP 2025 `ToolAnnotations`, injects a **20-line / 387-token** 100% static KV-cache prefix, syncs skills, and installs `-I -S` lazy-loaded fail-open `rtk` hooks (**43.17–48.75 ms**) across **10 AI coding clients** without overwriting existing user rules.

---

## 3-Layer Architecture

```mermaid
flowchart TB
    subgraph L1["Layer 1: Static KV-Cache Prefix & Progressive Disclosure"]
        TS["TOKEN_SHIELD.md<br/>100% static rules · 20 lines · 387 tok<br/>SHA-256 2de26b509ea1ee25..."]
        SK["skills/fast-nav/SKILL.md<br/>Synced across 8 agent skill dirs"]
    end

    subgraph L2["Layer 2: FastNavMCP Native Rust Server (stdio JSON-RPC + ToolAnnotations)"]
        SC["SessionCache<br/>Per-repo SQLite connection cache · 750 ms TTL"]
        GF["git_focus<br/>Parallel git status / diff / log"]
        RM["repo_map<br/>WalkParallel + Tree-sitter AST + PageRank"]
        LO["locate<br/>AST / FTS5 Trigram / Files / Regex"]
        RS["read_slice<br/>SQLite symbol lookup + batch line slicer"]
        SR["symbol_refs<br/>Full C# / XAML / TS / Python / Rust AST + Trigram"]
        EP["ensure_project_optimized<br/>Idempotent rule injector"]
        IDX[("SQLite WAL + FTS5 contentless_delete=1<br/>BLAKE3 Incremental Cache<br/>OS-Native Cache Dir")]
        RM & LO & RS & SR <--> SC
        SC <--> IDX
    end

    subgraph L3["Layer 3: Fail-Open CLI Shield & Auto-Provisioning (python -I -S)"]
        HK["~/.claude/hooks/claude_pretool_optimizer.py<br/>python -I -S · lazy imports · 43.17-48.75 ms"]
        SS["SessionStart Hook<br/>Auto-provisions new repos<br/>(FASTNAV_AUTO_PROVISION=0 to opt out)"]
        PT["PreToolUse Bash Hook<br/>Wraps safe CLI checks with rtk (FASTNAV_RTK_REWRITE=0)<br/>Respects ask/deny unless FASTNAV_HOOK_AUTO_ALLOW=1"]
        HK --> SS & PT
    end

    L1 -->|"Guides tool priority<br/>preserves prompt cache"| L2
    L2 <-->|"10 AI Clients<br/>(MCP JSON / TOML / OpenCode / Muse / Cline)"| L3
```

---

## One-Command Installation

### Prerequisites

- **Rust & Cargo** (`https://rustup.rs/`) for compiling the native `fast-nav-mcp` release binary (`--locked`).
- **Python 3.11+** (standard library only, zero mandatory third-party packages; `pip install tiktoken` is optional for exact benchmark tokenization).

### Windows (PowerShell)

Builds `target/release/fast-nav-mcp.exe` (`--locked`), temporarily bypasses 32-bit MinGW segments on `PATH` if present, safely rotates any locked running `.exe` to `.old`, installs the binary to `~/.local/bin/fast-nav-mcp.exe`, adds `~/.local/bin` to User `PATH` (unless `-NoPath` is set), synchronizes agents, and runs verification:

```powershell
.\install.ps1
```

Optional flags supported by [`install.ps1`](install.ps1):

| Flag | Effect |
| --- | --- |
| `-NoPath` | Skips adding `~/.local/bin` to User `PATH` (binary is still installed to `~/.local/bin/fast-nav-mcp.exe`). |
| `-InstallCliTools` | Installs companion CLI tools (`ripgrep`, `fd`, `ast-grep`, `rtk`) via Scoop or Cargo. |
| `-OnlyInstalled` | Only configures AI clients already detected on the machine. |
| `-ScanRoots "../projects","../workspace"` | Discovers and idempotently optimizes all code projects under the given directories. |

Examples with flags:

```powershell
.\install.ps1 -InstallCliTools -OnlyInstalled
.\install.ps1 -NoPath -ScanRoots "../projects","../workspace"
```

### macOS / Linux (POSIX `sh`)

Builds the release binary (`--locked`), atomically installs it to `~/.local/bin/fast-nav-mcp`, synchronizes installed AI clients (`--only-installed` by default), and verifies the deployment:

```bash
./install.sh
```

Optional flag supported by [`install.sh`](install.sh):

| Flag | Effect |
| --- | --- |
| `--all-agents` | Initializes MCP configs, rules, and skills for all 10 supported agent paths even if not yet installed. |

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

## Cross-Agent Sync (10 AI Clients)

[`scripts/sync_agents.py`](scripts/sync_agents.py) automatically detects the compiled binary (`target/release`, `~/.local/bin`, or `PATH`), respects `$XDG_CONFIG_HOME`, `$CODEX_HOME`, `$GEMINI_CLI_HOME`, and OS-native editor config paths, creates `.bak` backups before every edit, and writes atomically via temporary files.

| AI Client | MCP Registration | Global Rules (`TOKEN_SHIELD`) | Skills & Hooks |
| --- | --- | --- | --- |
| **Antigravity** | `$GEMINI_CLI_HOME/config/mcp_config.json` & `$GEMINI_CLI_HOME/antigravity/mcp_config.json` | `$GEMINI_CLI_HOME/config/rules/token-shield.md` (dedicated) | `$GEMINI_CLI_HOME/config/skills/fast-nav` |
| **Claude Code** | `~/.claude.json` (`mcpServers.fast-nav`) | `~/.claude/CLAUDE.md` (prepended for KV-cache prefix) | `~/.claude/skills/fast-nav` + standalone `~/.claude/hooks/claude_pretool_optimizer.py` (`python -I -S` `SessionStart` & `PreToolUse` in `~/.claude/settings.json`) |
| **Claude Desktop** | Windows: `%APPDATA%/Claude/claude_desktop_config.json`<br>macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`<br>Linux: `$XDG_CONFIG_HOME/Claude/claude_desktop_config.json` | - | - |
| **OpenAI Codex** | `$CODEX_HOME/config.toml` (`[mcp_servers.fast-nav]`, comment-preserving & validated with `tomllib`) | `$CODEX_HOME/AGENTS.md` (appended) | `$CODEX_HOME/skills/fast-nav` |
| **OpenCode** | `$XDG_CONFIG_HOME/opencode/opencode.json` (native `"mcp"` schema: `type: "local"`, `command: [binary]`; respects user `"enabled": false` without overwriting) | `$XDG_CONFIG_HOME/opencode/AGENTS.md` (appended) | `$XDG_CONFIG_HOME/opencode/skills/fast-nav` (+ `permission.skill["fast-nav"] = "allow"` when present) |
| **Cursor** | `~/.cursor/mcp.json` (`mcpServers.fast-nav`) | Project `.cursor/rules/token-shield.mdc` (`alwaysApply: true`) | - |
| **Gemini CLI** | `$GEMINI_CLI_HOME/settings.json` (`mcpServers.fast-nav`) | `$GEMINI_CLI_HOME/GEMINI.md` (appended) | `$GEMINI_CLI_HOME/skills/fast-nav` (native) |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` (`mcpServers.fast-nav`) | `~/.codeium/windsurf/memories/global_rules.md` (appended) | - |
| **Muse CLI** | `~/.config/muse/settings.json` (`$XDG_CONFIG_HOME/muse/settings.json`, preserves user keys, enforces `"schema_version": 1`, sets `mcpServers.fast-nav`) | `~/.config/muse/AGENTS.md` (appended) | `~/.config/muse/skills/fast-nav` |
| **Cline** | CLI `~/.cline/data/settings/cline_mcp_settings.json` + IDE extensions (`Antigravity` / `Code` / `Cursor` `globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json`, preserves `autoApprove` & `disabled`) | `~/Documents/Cline/Rules/token-shield.md` (dedicated) | `~/.cline/skills/fast-nav` |

Shared skills also sync to `~/.agents/skills/fast-nav` (8 skill directories total), and per-project optimization idempotently manages `AGENTS.md` / `.agents/AGENTS.md`, `CLAUDE.md` (if present), `GEMINI.md` (if present), `.agents/rules/token-shield.md`, `.cursor/rules/token-shield.mdc`, and `.mcp.json` (if present).

---

## MCP Tool Reference (6 Tools, 584 Tokens)

Implemented in [`src/mcp.rs`](src/mcp.rs) over stdio JSON-RPC 2.0 (`initialize`, `ping`, `tools/list`, `resources/list`, `prompts/list`, `tools/call`) with a per-repo `SessionCache` (`750 ms` `SYNC_TTL`). Negotiates `2024-*`, `2025-*`, and `2026-*` MCP protocol versions (defaulting to `2024-11-05`) and stays strictly silent on JSON-RPC notifications without an `id`.

- **Measured `tools/list` footprint (including `annotations`):** **584** `o200k_base` / **548** `cl100k_base` tokens (`2,333` bytes) for the tool array; **600** / **563** tokens (`2,377` bytes) for the full JSON-RPC envelope; **0.06 ms** warm p50.

| Tool | Required Params | Optional Params (Defaults) | MCP `ToolAnnotations` (`readOnly` / `idempotent` / `destructive` / `openWorld`) | Purpose |
| --- | --- | --- | --- | --- |
| `repo_map` | `root` | `focus_files` (`string[]`), `max_tokens` (`1024`) | `true` / `true` / `false` / `false` | PageRank-ranked symbol map biased on `focus_files` and git dirty files within the token budget. |
| `locate` | `root`, `query` | `mode` (`"auto"` \| `"symbol"` \| `"trigram"` \| `"files"` \| `"regex"`), `glob`, `limit` (`25`) | `true` / `true` / `false` / `false` | Fast TSV search across AST symbols, `contentless_delete=1` FTS5 trigrams, file paths, or parallel regex. |
| `read_slice` | `targets` (`[{ path, start_line?, end_line?, symbol?, context_lines? }]`) | `root` | `true` / `true` / `false` / `false` | Batch-reads code by session-cached SQLite AST symbol lookup or line range; auto-reads full files when `<=120` lines. |
| `symbol_refs` | `root`, `symbol` | `limit` (`30`) | `true` / `true` / `false` / `false` | Combines full C#/XAML/TS/Python/Rust AST defs/refs with FTS5 trigram cross-checks to catch comments, strings, docs, and XAML bindings. |
| `git_focus` | `root` | - | `true` / `true` / `false` / `false` | Parallel git status, diff stat, recent commits, and hot files in one compact call. |
| `ensure_project_optimized` | `root` | `apply` (`true`) | `false` / `true` / `false` / `false` | Idempotently checks (`apply=false`) or installs (`apply=true`) `TOKEN_SHIELD` markers without overwriting existing project rules. |

---

## Token Shield Mechanics & Hooks

### 1. Static KV-Cache Prefix (`rules/TOKEN_SHIELD.md`)

Prompt KV-caches break whenever timestamps, absolute paths, or session IDs enter system or rule prefixes. [`rules/TOKEN_SHIELD.md`](rules/TOKEN_SHIELD.md) is engineered as an immutable, marker-bounded block (`<!-- TOKEN_SHIELD_START -->` ... `<!-- TOKEN_SHIELD_END -->`):

- **Size:** `20` lines (budget cap `<= 45`), **387** `o200k_base` / **386** `cl100k_base` tokens (`1,509` bytes).
- **Determinism:** Zero dynamic markers; identical `SHA-256` across calls (`2de26b509ea1ee25...`).
- **Non-destructive sync:** Prepended into `~/.claude/CLAUDE.md` and project `CLAUDE.md` to preserve cache prefixes, while leaving all user-authored rules outside the markers untouched.
- **Speed:** `ensure_project_optimized` completes a cold `apply=true` in **1.17 ms** p50 (p95 `7.43 ms`, `preserved=True`, `idempotent=True`) and a warm dry-run (`apply=false`) in **0.28 ms** p50 (p95 `0.40 ms`).

### 2. Ultra-Fast Standalone Claude Code Hooks (`python -I -S` + Lazy Imports)

`sync_agents.py` copies [`scripts/claude_pretool_optimizer.py`](scripts/claude_pretool_optimizer.py) into `~/.claude/hooks/` so it remains standalone even if the repo moves, and registers both events in `~/.claude/settings.json` with `python -I -S` (isolated mode, skipping `site` startup). Top-level imports are restricted to `json`, `os`, `re`, and `sys` (`pathlib`, `tempfile`, and `sync_agents` are lazy-imported only on unoptimized `SessionStart`, and `rtk` lookup avoids `shutil`), cutting cold subprocess latency to **43–49 ms**:

- **`SessionStart` hook (`43.51 ms` p50, p95 `44.14 ms`):** Auto-provisions new source repositories once. Opt out with `FASTNAV_AUTO_PROVISION=0`.
- **`PreToolUse` (`Bash`) hook:** Rewrites safe single-command checks (`git status` -> `rtk git status`, **48.75 ms** p50, p95 `50.62 ms`) while **failing open** on piped, chained, redirected, or subshell commands (`git status | grep modified` -> `ignored_fail_open=True`, **43.17 ms** p50, p95 `43.98 ms`).
- **Expanded `RTK_ALLOW_RE` allowlist** (verified against `rtk 1.2.1`): `git status|diff|log|show`, read-only `git branch` (`-a`/`-r`/`-v`/`--all`/`--remotes`/`--verbose`/`--list`/`--show-current`, strictly excluding mutating flags or branch creation), `gh pr|issue|run list|view|status|checks|diff`, `cargo test|clippy|build|check`, `dotnet test|build`, `pytest` / `python -m pytest` / `uv run pytest`, `ruff check` / `ruff format --check`, `mypy`, `vitest`, `jest`, `tsc`, and `docker ps|images|logs`.
- **Opt-out & Permission Controls:**
  - `FASTNAV_RTK_REWRITE=0` - disables `PreToolUse` `rtk` command rewriting.
  - `FASTNAV_HOOK_AUTO_ALLOW=1` - emits `"permissionDecision": "allow"` on rewritten commands (omitted by default so Claude Code user `ask`/`deny` permission rules are always respected).
  - `FASTNAV_AUTO_PROVISION=0` - disables `SessionStart` project auto-provisioning.
- **`rtk` CLI Compression & Empirical Fail-Open:**
  - `rtk git status` vs `git status`: `193` vs `295` tok (**-34.6%**)
  - `rtk git log -n 20` vs `git log -n 20`: `520` vs `1,585` tok (**-67.2%**)
  - `rtk ls` vs `cmd /c dir /a`: `44` vs `510` tok (**-91.4%**)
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
