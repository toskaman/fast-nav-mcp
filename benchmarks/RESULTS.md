# FastNavMCP — Measured Benchmark Results

> Generated automatically by `benchmarks/run_benchmarks.py`. Zero synthetic or extrapolated numbers; all values were measured directly on this machine.

## Environment & Methodology

| Parameter | Value |
| --- | --- |
| Timestamp (UTC) | `2026-11-29T02:54:58Z` |
| OS / Platform | `Windows 10` (`win32`) |
| CPU | `AMD64 Family 25 Model 33 Stepping 2, AuthenticAMD (16 logical cores)` |
| Python | `3.14.4` |
| `fast-nav-mcp` Version | `0.1.0` |
| Tokenizer Mode | `tiktoken` |
| Iterations | warmup=`3`, warm runs=`15`, cold runs=`10` |
| Optional CLI Tools | `rg`=yes, `fd`=yes, `rtk`=yes, `git`=yes, `tiktoken`=yes |

## 1. MCP Boot & Schema Footprint

| Metric | Min | p50 | Mean | p95 | Footprint (`o200k` / `cl100k` / bytes) |
| --- | ---: | ---: | ---: | ---: | --- |
| `initialize` (cold spawn + handshake) | 2.31 ms | **2.59 ms** | 2.59 ms | 2.80 ms | — |
| `tools/list` (6 tools, warm) | 0.04 ms | **0.04 ms** | 0.04 ms | 0.06 ms | array: **539** / 510 tok (2381 B)<br>JSON-RPC: **555** / 525 tok (2425 B) |

## 2. Multi-Repo Indexing & `repo_map` (Cold vs Warm vs SQLite WAL)

| Repo | Files (indexed / shown) | Symbols | Cold p50 / p95 | Warm p50 / p95 | Speedup | Cold Throughput | SQLite WAL DB | `repo_map` Tokens (`o200k` text / JSON-RPC) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | 26 / 7 | 191 | 87.79 / 102.63 ms | **23.93** / 25.71 ms | 3.67x | 296 files/s | 696.0 KB | 1348 / 1411 |
| `GeminiNeonBridge` | 18 / 7 | 386 | 106.03 / 111.09 ms | **21.48** / 23.42 ms | 4.94x | 170 files/s | 1004.0 KB | 1233 / 1306 |
| `Insecam` | 1257 / 5 | 5230 | 2232.92 / 2289.30 ms | **73.21** / 88.16 ms | 30.5x | 563 files/s | 43780.0 KB | 1043 / 1139 |
| `DiscordPlus` | 687 / 7 | 2112 | 423.42 / 443.60 ms | **51.02** / 52.18 ms | 8.3x | 1622 files/s | 6384.0 KB | 1190 / 1302 |

## 3. File & Symbol Targeting (`locate`) vs Baselines

### 3a. File Discovery (`locate(mode="files")` vs `fd` vs PowerShell / `os.walk`)

| Repo | Query | `locate(files)` p50 / p95 | `fd` p50 / p95 | PowerShell `Get-ChildItem` | Python `os.walk` |
| --- | --- | ---: | ---: | ---: | ---: |
| `FastNavMCP` | `.rs` | **3.08 ms (p95: 3.88 ms)** | 13.44 ms (p95: 14.83 ms) | 201.65 ms (p95: 221.24 ms) | 0.47 ms (p95: 0.52 ms) |
| `GeminiNeonBridge` | `.py` | **1.91 ms (p95: 2.21 ms)** | 13.95 ms (p95: 14.71 ms) | 156.32 ms (p95: 171.15 ms) | 0.27 ms (p95: 0.31 ms) |
| `Insecam` | `.cs` | **35.55 ms (p95: 36.49 ms)** | 15.97 ms (p95: 18.32 ms) | 331.58 ms (p95: 360.34 ms) | 9.86 ms (p95: 10.52 ms) |
| `DiscordPlus` | `.ts` | **19.48 ms (p95: 20.20 ms)** | 13.49 ms (p95: 14.30 ms) | 1049.88 ms (p95: 1108.93 ms) | 17.57 ms (p95: 24.61 ms) |

### 3b. Symbol / Literal Search (`locate` vs Naive `grep-top-3` vs `read-all`)

| Repo | Query | `locate(symbol)` p50 (tok) | `locate(trigram)` p50 (tok) | `locate(regex)` p50 (tok) | `locate(auto)` p50 (tok) | `grep-top-3` p50 (tok) | `read-all` tok | Savings (`auto` vs `grep-top-3` / `read-all`) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | `ensure_project_optimized` | 3.16 ms (96) | 4.21 ms (773) | 4.46 ms (789) | **4.02 ms** (736) | 17.56 ms (10,115) | 77,404 | **-92.7%** / **-99.0%** |
| `GeminiNeonBridge` | `sleep` | 2.05 ms (44) | 2.80 ms (326) | 3.04 ms (350) | **3.03 ms** (305) | 17.31 ms (46,091) | 120,695 | **-99.3%** / **-99.8%** |
| `Insecam` | `Contains` | 38.75 ms (591) | 57.41 ms (1185) | 51.76 ms (829) | **50.82 ms** (898) | 98.74 ms (87,442) | 12,790,617 | **-99.0%** / **-100.0%** |
| `DiscordPlus` | `definePlugin` | 20.10 ms (65) | 24.74 ms (543) | 29.35 ms (510) | **25.75 ms** (534) | 23.08 ms (26,925) | 870,524 | **-98.0%** / **-99.9%** |

## 4. `read_slice` Surgical Slicing vs Full-File Reads

| Repo | Large File (lines) | Full File (`o200k`) | `read_slice(symbol)` p50 / tok / savings | `read_slice(range)` p50 / tok / savings | Small File `auto-full` (<=120L) |
| --- | --- | ---: | --- | --- | --- |
| `FastNavMCP` | `src/indexer.rs` (1140L) | 8,668 | 6.68 ms / 240 tok / **-97.2%** | 0.08 ms / 291 tok / **-96.6%** | `README.md` (59L, tag=True, 0.10 ms) |
| `GeminiNeonBridge` | `tests/test_bridge_v23.py` (929L) | 8,665 | 8.64 ms / 546 tok / **-93.7%** | 0.12 ms / 483 tok / **-94.4%** | `extension/manifest.json` (46L, tag=True, 0.09 ms) |
| `Insecam` | `src/CamGuardianPro.Infrastructure/Video/FfmpegRtspProxy.cs` (1466L) | 13,268 | 19.08 ms / 445 tok / **-96.7%** | 0.12 ms / 406 tok / **-96.9%** | `src/CamGuardianPro.Infrastructure/Export/CsvExporter.cs` (65L, tag=True, 0.09 ms) |
| `DiscordPlus` | `src/plugins/fakeNitro/index.tsx` (963L) | 8,678 | 5.25 ms / 416 tok / **-95.2%** | 0.08 ms / 392 tok / **-95.5%** | `src/api/MemberListDecorators.tsx` (65L, tag=True, 0.07 ms) |

## 5. `symbol_refs` Hybrid Recall (AST + Trigram vs Pure AST)

| Repo | Symbol | DEFS | `ast+text` | `ast`-only | `text`-only (comments/strings/XAML) | Extra Recall vs Pure AST | Latency p50 / p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | `ensure_project_optimized` | 1 | 12 | 0 | **19** | +158.3% | 4.58 ms (p95: 4.96 ms) |
| `GeminiNeonBridge` | `BridgeConfig` | 1 | 9 | 1 | **17** | +170.0% | 3.70 ms (p95: 4.19 ms) |
| `Insecam` | `HasMultipleStreams` | 2 | 0 | 0 | **17** | n/a | 43.12 ms (p95: 44.43 ms) |
| `DiscordPlus` | `definePlugin` | 1 | 50 | 0 | **0** | +0.0% | 28.78 ms (p95: 29.14 ms) |

## 6. `git_focus` vs `git status + git diff + git log -n 5`

| Repo | `git_focus` p50 / p95 | Baseline `git` p50 / p95 | `git_focus` (`o200k`) | Baseline (`o200k`) | Token Savings | Unstaged Diff? |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `FastNavMCP` | **75.43 ms (p95: 77.54 ms)** | 55.74 ms (p95: 59.45 ms) | 103 | 154 | **-33.1%** | no (clean) |
| `GeminiNeonBridge` | n/a (not_a_git_repo) | — | — | — | — | — |
| `Insecam` | n/a (not_a_git_repo) | — | — | — | — | — |
| `DiscordPlus` | **87.22 ms (p95: 91.33 ms)** | 64.34 ms (p95: 67.72 ms) | 464 | 1466 | **-68.3%** | yes |

## 7. Cross-Agent Token Shield Layers

### 7a. `TOKEN_SHIELD.md` Static KV-Cache Prefix

| Check | Measured Value |
| --- | --- |
| Lines (cap <= 45) | `20` (`within_budget=True`) |
| Tokens (`o200k_base` / `cl100k_base` / bytes) | **372** / 370 / 1463 B |
| SHA-256 Stable Across Calls | `True` (`0945f72dfdb18329...`) |
| Zero Dynamic Markers | `True` |

### 7b. `claude_pretool_optimizer.py` Subprocess Hooks

| Hook Event | Behavior Verified | Latency p50 / p95 |
| --- | --- | ---: |
| `SessionStart` (optimized repo, `real_optimized_repo`) | exit=0: `True` | 85.64 ms (p95: 87.29 ms) |
| `PreToolUse` (`git status`) | rewritten=`rtk git status` (rtk_on_path=`True`) | 91.97 ms (p95: 103.07 ms) |
| `PreToolUse` (`git status | grep modified`) | ignored_fail_open=`True` | 86.09 ms (p95: 89.23 ms) |

### 7c. `rtk` CLI Compression & Empirical Fail-Open

| Command | Raw (`o200k`) | `rtk` (`o200k`) | Token Savings | Raw p50 | `rtk` p50 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `rtk git log -n 20` vs `git log -n 20` | 1585 | 520 | **-67.2%** | 18.25 ms | 42.13 ms |
| `rtk git status` vs `git status` | 288 | 186 | **-35.4%** | 25.08 ms | 73.74 ms |
| `rtk ls` vs `cmd /c dir /a` | 488 | 38 | **-92.2%** | 5.95 ms | 57.91 ms |

- **Empirical fail-open check** (`git rev-parse --verify __fastnav_nonexistent_ref_failopen_check__`): `raw_rc=128`, `rtk_rc=128`, `exit_code_preserved=True`, `error_output_preserved=True`, **`fail_open_passed=True`**.
- Windows collision safeguard: skipped `rtk tree, rtk find, rtk wc`.

### 7d. `ensure_project_optimized` Speed & Idempotency

| Mode | Verification | Latency p50 / p95 |
| --- | --- | ---: |
| Cold `apply=true` (TempDir) | preserved=`True`, idempotent=`True` | 1.14 ms (p95: 1.27 ms) |
| Warm `apply=false` (`FastNavMCP`) | dry-run check | 0.23 ms (p95: 0.29 ms) |
