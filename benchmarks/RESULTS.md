# FastNavMCP — Measured Benchmark Results

> Generated automatically by `benchmarks/run_benchmarks.py`. Zero synthetic or extrapolated numbers; all values were measured directly on this machine.

## Environment & Methodology

| Parameter | Value |
| --- | --- |
| Timestamp (UTC) | `2026-11-29T03:33:14Z` |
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
| `initialize` (cold spawn + handshake) | 2.42 ms | **2.60 ms** | 2.64 ms | 2.94 ms | — |
| `tools/list` (6 tools, warm) | 0.05 ms | **0.06 ms** | 0.06 ms | 0.08 ms | array: **584** / 548 tok (2333 B)<br>JSON-RPC: **600** / 563 tok (2377 B) |

## 2. Multi-Repo Indexing & `repo_map` (Cold vs Warm vs SQLite WAL)

| Repo | Files (indexed / shown) | Symbols | Cold p50 / p95 | Warm p50 / p95 | Speedup | Cold Throughput | SQLite WAL DB | `repo_map` Tokens (`o200k` text / JSON-RPC) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | 26 / 8 | 228 | 88.99 / 91.76 ms | **22.49** / 23.55 ms | 3.96x | 292 files/s | 559.1 KB | 1319 / 1383 |
| `GeminiNeonBridge` | 18 / 18 | 386 | 83.82 / 89.78 ms | **1.77** / 2.15 ms | 47.38x | 215 files/s | 732.1 KB | 1253 / 1339 |
| `Insecam` | 748 / 10 | 6725 | 1078.67 / 1117.12 ms | **27.85** / 29.43 ms | 38.73x | 693 files/s | 17515.3 KB | 1103 / 1195 |
| `DiscordPlus` | 687 / 12 | 2126 | 361.27 / 376.66 ms | **32.63** / 34.64 ms | 11.07x | 1902 files/s | 3311.1 KB | 1199 / 1303 |

## 3. File & Symbol Targeting (`locate`) vs Baselines

### 3a. File Discovery (`locate(mode="files")` vs `fd` vs PowerShell / `os.walk`)

| Repo | Query | `locate(files)` p50 / p95 | `fd` p50 / p95 | PowerShell `Get-ChildItem` | Python `os.walk` |
| --- | --- | ---: | ---: | ---: | ---: |
| `FastNavMCP` | `.rs` | **0.20 ms (p95: 0.28 ms)** | 14.97 ms (p95: 20.67 ms) | 206.06 ms (p95: 217.61 ms) | 0.47 ms (p95: 0.55 ms) |
| `GeminiNeonBridge` | `.py` | **0.17 ms (p95: 0.23 ms)** | 13.82 ms (p95: 14.49 ms) | 163.37 ms (p95: 190.44 ms) | 0.27 ms (p95: 0.31 ms) |
| `Insecam` | `.cs` | **0.69 ms (p95: 0.91 ms)** | 13.64 ms (p95: 15.01 ms) | 302.42 ms (p95: 316.50 ms) | 9.80 ms (p95: 10.36 ms) |
| `DiscordPlus` | `.ts` | **0.28 ms (p95: 0.33 ms)** | 13.50 ms (p95: 14.05 ms) | 1035.72 ms (p95: 1042.38 ms) | 17.01 ms (p95: 18.00 ms) |

### 3b. Symbol / Literal Search (`locate` vs Naive `grep-top-3` vs `read-all`)

| Repo | Query | `locate(symbol)` p50 (tok) | `locate(trigram)` p50 (tok) | `locate(regex)` p50 (tok) | `locate(auto)` p50 (tok) | `grep-top-3` p50 (tok) | `read-all` tok | Savings (`auto` vs `grep-top-3` / `read-all`) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | `clean_canonical` | 0.25 ms (42) | 0.70 ms (336) | 1.05 ms (353) | **0.68 ms** (338) | 17.88 ms (11,390) | 98,828 | **-97.0%** / **-99.7%** |
| `GeminiNeonBridge` | `sleep` | 0.25 ms (44) | 0.68 ms (326) | 0.98 ms (350) | **0.81 ms** (305) | 18.03 ms (46,091) | 120,740 | **-99.3%** / **-99.8%** |
| `Insecam` | `Contains` | 1.04 ms (591) | 3.08 ms (968) | 3.76 ms (829) | **3.94 ms** (911) | 91.02 ms (87,442) | 2,829,455 | **-99.0%** / **-100.0%** |
| `DiscordPlus` | `definePlugin` | 0.39 ms (65) | 2.01 ms (485) | 3.04 ms (510) | **2.29 ms** (484) | 22.38 ms (27,241) | 870,569 | **-98.2%** / **-99.9%** |

## 4. `read_slice` Surgical Slicing vs Full-File Reads

| Repo | Large File (lines) | Full File (`o200k`) | `read_slice(symbol)` p50 / tok / savings | `read_slice(range)` p50 / tok / savings | Small File `auto-full` (<=120L) |
| --- | --- | ---: | --- | --- | --- |
| `FastNavMCP` | `src/indexer.rs` (1446L) | 11,079 | 0.28 ms / 265 tok / **-97.6%** | 0.17 ms / 319 tok / **-97.1%** | `install.sh` (89L, tag=True, 0.14 ms) |
| `GeminiNeonBridge` | `tests/test_bridge_v23.py` (929L) | 8,665 | 0.31 ms / 546 tok / **-93.7%** | 0.17 ms / 483 tok / **-94.4%** | `extension/manifest.json` (46L, tag=True, 0.14 ms) |
| `Insecam` | `src/CamGuardianPro.Infrastructure/Video/FfmpegRtspProxy.cs` (1466L) | 13,268 | 0.33 ms / 445 tok / **-96.7%** | 0.20 ms / 406 tok / **-96.9%** | `src/CamGuardianPro.Infrastructure/Export/CsvExporter.cs` (65L, tag=True, 0.16 ms) |
| `DiscordPlus` | `src/plugins/fakeNitro/index.tsx` (963L) | 8,678 | 0.31 ms / 416 tok / **-95.2%** | 0.19 ms / 392 tok / **-95.5%** | `src/api/MemberListDecorators.tsx` (65L, tag=True, 0.17 ms) |

## 5. `symbol_refs` Hybrid Recall (AST + Trigram vs Pure AST)

| Repo | Symbol | DEFS | `ast+text` | `ast`-only | `text`-only (comments/strings/XAML) | Extra Recall vs Pure AST | Latency p50 / p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `FastNavMCP` | `ensure_project_optimized` | 1 | 6 | 0 | **27** | +450.0% | 0.68 ms (p95: 0.87 ms) |
| `GeminiNeonBridge` | `BridgeConfig` | 1 | 9 | 1 | **17** | +170.0% | 0.70 ms (p95: 0.82 ms) |
| `Insecam` | `HasMultipleStreams` | 2 | 15 | 0 | **2** | +13.3% | 1.08 ms (p95: 1.25 ms) |
| `DiscordPlus` | `definePlugin` | 1 | 50 | 0 | **0** | +0.0% | 2.39 ms (p95: 2.55 ms) |

## 6. `git_focus` vs `git status + git diff + git log -n 5`

| Repo | `git_focus` p50 / p95 | Baseline `git` p50 / p95 | `git_focus` (`o200k`) | Baseline (`o200k`) | Token Savings | Unstaged Diff? |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `FastNavMCP` | **48.75 ms (p95: 49.91 ms)** | 66.07 ms (p95: 68.02 ms) | 491 | 65213 | **-99.2%** | yes |
| `GeminiNeonBridge` | n/a (not_a_git_repo) | — | — | — | — | — |
| `Insecam` | n/a (not_a_git_repo) | — | — | — | — | — |
| `DiscordPlus` | **51.00 ms (p95: 52.77 ms)** | 65.02 ms (p95: 68.82 ms) | 471 | 1473 | **-68.0%** | yes |

## 7. Cross-Agent Token Shield Layers

### 7a. `TOKEN_SHIELD.md` Static KV-Cache Prefix

| Check | Measured Value |
| --- | --- |
| Lines (cap <= 45) | `20` (`within_budget=True`) |
| Tokens (`o200k_base` / `cl100k_base` / bytes) | **387** / 386 / 1509 B |
| SHA-256 Stable Across Calls | `True` (`2de26b509ea1ee25...`) |
| Zero Dynamic Markers | `True` |

### 7b. `claude_pretool_optimizer.py` Subprocess Hooks

| Hook Event | Behavior Verified | Latency p50 / p95 |
| --- | --- | ---: |
| `SessionStart` (optimized repo, `real_optimized_repo`) | exit=0: `True` | 43.51 ms (p95: 44.14 ms) |
| `PreToolUse` (`git status`) | rewritten=`rtk git status` (rtk_on_path=`True`) | 48.75 ms (p95: 50.62 ms) |
| `PreToolUse` (`git status | grep modified`) | ignored_fail_open=`True` | 43.17 ms (p95: 43.98 ms) |

### 7c. `rtk` CLI Compression & Empirical Fail-Open

| Command | Raw (`o200k`) | `rtk` (`o200k`) | Token Savings | Raw p50 | `rtk` p50 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `rtk git log -n 20` vs `git log -n 20` | 1585 | 520 | **-67.2%** | 18.73 ms | 43.59 ms |
| `rtk git status` vs `git status` | 295 | 193 | **-34.6%** | 24.64 ms | 72.41 ms |
| `rtk ls` vs `cmd /c dir /a` | 510 | 44 | **-91.4%** | 5.66 ms | 55.19 ms |

- **Empirical fail-open check** (`git rev-parse --verify __fastnav_nonexistent_ref_failopen_check__`): `raw_rc=128`, `rtk_rc=128`, `exit_code_preserved=True`, `error_output_preserved=True`, **`fail_open_passed=True`**.
- Windows collision safeguard: skipped `rtk tree, rtk find, rtk wc`.

### 7d. `ensure_project_optimized` Speed & Idempotency

| Mode | Verification | Latency p50 / p95 |
| --- | --- | ---: |
| Cold `apply=true` (TempDir) | preserved=`True`, idempotent=`True` | 1.17 ms (p95: 7.43 ms) |
| Warm `apply=false` (`FastNavMCP`) | dry-run check | 0.28 ms (p95: 0.40 ms) |
