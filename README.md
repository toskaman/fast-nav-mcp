<div align="center">

# FastNavMCP

**Ultra-fast, cross-platform local MCP server + Cross-Agent Token Shield for surgical, token-minimal code navigation.**

[![CI](https://img.shields.io/github/actions/workflow/status/toskaman/fast-nav-mcp/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/toskaman/fast-nav-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)
[![Rust](https://img.shields.io/badge/rust-2021-orange?style=flat-square&logo=rust)](Cargo.toml)
[![MCP](https://img.shields.io/badge/MCP-2025--03--26-purple?style=flat-square)](https://modelcontextprotocol.io/)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey?style=flat-square)](#one-command-installation)

*Tree-sitter AST · PageRank RepoMap · SQLite FTS5 Trigram · BLAKE3 Incremental Cache · KV-Cache Static Prefix · Fail-Open RTK Shield*

</div>

---

## Why FastNavMCP?

AI coding agents routinely burn **60–90% of their context window** on redundant file dumps, brute-force grep loops, verbose test logs, and dynamic rule preambles that bust prompt KV-caches.

**FastNavMCP** fixes all three bottlenecks in a single native Rust binary + zero-dependency Python 3.11+ sync layer:

1. **Sub-100 ms Repo Understanding:** Incremental Tree-sitter parsing + cross-file PageRank maps a 1,200+ file codebase into a token-budgeted skeleton (`repo_map`) in ~73 ms warm.
2. **Surgical Code Reads (-99.48% Tokens):** Batch AST-symbol and line-range slicing (`read_slice`) eliminates full-file dumps while automatically reading small files (<= 120 lines) in one round-trip.
3. **Cross-Agent Token Shield:** One command installs the MCP server, a **100% static KV-cache-safe rule block**, progressive-disclosure skills, and fail-open `rtk` command hooks across **8 AI coding clients** without overwriting existing user rules.

---

## 3-Layer Architecture

```mermaid
flowchart TB
    subgraph L1["Layer 1 — Static KV-Cache Prefix & Progressive Disclosure"]
        TS["TOKEN_SHIELD.md<br/>100% static rules · zero timestamps/paths"]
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
