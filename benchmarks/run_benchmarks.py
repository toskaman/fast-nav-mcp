#!/usr/bin/env python3
"""
FastNavMCP Reproducible Benchmark Suite (Python 3.11+, zero mandatory dependencies).

Measures end-to-end latency (min / p50 / mean / p95 via time.perf_counter_ns) and
exact LLM token consumption (o200k_base & cl100k_base via tiktoken when installed,
clean bytes.div_ceil(4) fallback otherwise) across 7 dimensions:

  (a) MCP Boot & Schema Footprint (`initialize`, `tools/list`)
  (b) Multi-Repo Indexing & `repo_map` (Cold isolated cache vs Warm vs SQLite WAL footprint)
  (c) File & Symbol Targeting (`locate`) vs Baselines (`fd`, `Get-ChildItem`/`os.walk`,
      `grep-top-3`, `read-all`)
  (d) `read_slice` Surgical Slicing (AST symbol & line range) vs Full-File Reads + Small File (`auto-full`)
  (e) `symbol_refs` Hybrid Recall (AST + Trigram vs Pure AST)
  (f) `git_focus` vs `git status + git diff + git log -n 5`
  (g) Cross-Agent Token Shield Layers (`TOKEN_SHIELD.md` static KV-cache prefix,
      `claude_pretool_optimizer.py` hooks, `rtk` CLI + empirical fail-open check,
      `ensure_project_optimized` cold/warm & idempotency)

Cross-platform: Windows, macOS, Linux. Never mutates user global caches or target repos.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
RULES_FILE = REPO_ROOT / "rules" / "TOKEN_SHIELD.md"
HOOK_SCRIPT = REPO_ROOT / "scripts" / "claude_pretool_optimizer.py"
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync_agents.py"

SKIP_DIRS_FALLBACK = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "target",
    "dist",
    "build",
    "out",
    "bin",
    "obj",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".turbo",
    ".cache",
    ".vs",
    ".idea",
}

CODE_EXT_PRIORITY = {
    ".rs",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".cs",
    ".go",
    ".java",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".lua",
    ".luau",
    ".ps1",
    ".rb",
    ".php",
    ".swift",
    ".kt",
}

# Dynamic marker patterns forbidden inside static KV-cache rules
DYNAMIC_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("iso_date", re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")),
    ("clock_time", re.compile(r"\b\d{2}:\d{2}(?::\d{2})?\b")),
    ("uuid", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("template_var", re.compile(r"(\{\{[^}]+\}\}|\$\{[^}]+\}|%(?:DATE|TIME|USERNAME|USERPROFILE)%)")),
    ("abs_user_path", re.compile(r"(?:[A-Za-z]:\\Users\\|/Users/|/home/)[^\s`\"']+")),
]


def configure_utf8_stdio() -> None:
    """Prevents cp1252 / locale UnicodeEncodeError on Windows and minimal containers."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class TokenCounter:
    """Counts tokens using tiktoken (o200k_base & cl100k_base) when available, else bytes.div_ceil(4)."""

    def __init__(self) -> None:
        self.mode = "fallback_bytes_div_ceil_4"
        self._enc_o200k: Any = None
        self._enc_cl100k: Any = None
        try:
            import tiktoken  # type: ignore[import-not-found]

            self._enc_o200k = tiktoken.get_encoding("o200k_base")
            self._enc_cl100k = tiktoken.get_encoding("cl100k_base")
            self.mode = "tiktoken"
        except Exception:
            self._enc_o200k = None
            self._enc_cl100k = None
            self.mode = "fallback_bytes_div_ceil_4"

    @staticmethod
    def _fallback_count(text: str) -> int:
        nbytes = len(text.encode("utf-8", errors="replace"))
        return (nbytes + 3) // 4

    def count(self, text: str) -> dict[str, int]:
        nbytes = len(text.encode("utf-8", errors="replace"))
        if self._enc_o200k is not None and self._enc_cl100k is not None:
            o200k = len(self._enc_o200k.encode(text, disallowed_special=()))
            cl100k = len(self._enc_cl100k.encode(text, disallowed_special=()))
        else:
            approx = (nbytes + 3) // 4
            o200k = approx
            cl100k = approx
        return {
            "bytes": nbytes,
            "o200k_base": o200k,
            "cl100k_base": cl100k,
        }


def percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolated percentile (0..100) matching standard statistical convention."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def compute_stats(samples_ms: list[float]) -> dict[str, Any]:
    if not samples_ms:
        return {"n": 0, "min_ms": 0.0, "p50_ms": 0.0, "mean_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    s = sorted(samples_ms)
    return {
        "n": len(s),
        "min_ms": round(s[0], 3),
        "p50_ms": round(percentile(s, 50.0), 3),
        "mean_ms": round(sum(s) / len(s), 3),
        "p95_ms": round(percentile(s, 95.0), 3),
        "max_ms": round(s[-1], 3),
    }


def pct_savings(baseline: int | float, candidate: int | float) -> float | None:
    if baseline <= 0:
        return None
    return round((1.0 - (float(candidate) / float(baseline))) * 100.0, 2)


def safe_rmtree(path: Path, retries: int = 8, delay_s: float = 0.08) -> None:
    """Windows-safe recursive removal with short retries for SQLite WAL handle release."""
    for attempt in range(retries):
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
            return
        except OSError:
            if attempt + 1 < retries:
                time.sleep(delay_s)
    shutil.rmtree(path, ignore_errors=True)


def make_isolated_cache_env(cache_dir: Path) -> dict[str, str]:
    """Builds a subprocess environment redirecting FastNavMCP cache to an isolated directory."""
    env = os.environ.copy()
    cache_str = str(cache_dir)
    env["LOCALAPPDATA"] = cache_str
    env["XDG_CACHE_HOME"] = cache_str
    if sys.platform == "darwin":
        # macOS cache lookup may check XDG_CACHE_HOME or HOME/Library/Caches
        env["HOME"] = cache_str
        (cache_dir / "Library" / "Caches").mkdir(parents=True, exist_ok=True)
    return env


def detect_binary(explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p.resolve()
        raise FileNotFoundError(f"Specified --binary does not exist: {explicit}")

    exe_name = "fast-nav-mcp.exe" if os.name == "nt" else "fast-nav-mcp"
    candidates = [
        REPO_ROOT / "target" / "release" / exe_name,
        REPO_ROOT / "target" / "debug" / exe_name,
        Path.home() / ".local" / "bin" / exe_name,
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    on_path = shutil.which(exe_name) or shutil.which("fast-nav-mcp")
    if on_path:
        return Path(on_path).resolve()
    raise FileNotFoundError(
        f"Could not locate `{exe_name}`. Build it first with `cargo build --release` or pass --binary."
    )


def detect_cpu_info() -> str:
    cpu = platform.processor() or ""
    if sys.platform.startswith("linux") and (not cpu or cpu == platform.machine()):
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
    elif sys.platform == "darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=3).strip()
            if out:
                cpu = out
        except Exception:
            pass
    elif os.name == "nt" and not cpu:
        cpu = os.environ.get("PROCESSOR_IDENTIFIER", "")
    cores = os.cpu_count() or 0
    return f"{cpu or platform.machine()} ({cores} logical cores)"


def run_cmd_timed(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    stdin_bytes: bytes | None = None,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Runs an external command with nanosecond timing and safe UTF-8 decoding."""
    t0 = time.perf_counter_ns()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        return {
            "timed_out": False,
            "returncode": proc.returncode,
            "stdout": proc.stdout.decode("utf-8", errors="replace"),
            "stderr": proc.stderr.decode("utf-8", errors="replace"),
            "elapsed_ms": elapsed_ms,
        }
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        out_b = exc.stdout if isinstance(exc.stdout, (bytes, bytearray)) else b""
        err_b = exc.stderr if isinstance(exc.stderr, (bytes, bytearray)) else b""
        return {
            "timed_out": True,
            "returncode": -1,
            "stdout": bytes(out_b).decode("utf-8", errors="replace"),
            "stderr": bytes(err_b).decode("utf-8", errors="replace"),
            "elapsed_ms": elapsed_ms,
        }


class McpClient:
    """Line-delimited JSON-RPC 2.0 stdio client for `fast-nav-mcp`."""

    def __init__(self, binary: Path, *, env: dict[str, str] | None = None) -> None:
        self.binary = binary
        self.env = env
        self.proc: subprocess.Popen[bytes] | None = None
        self._next_id = 1

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [str(self.binary)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env,
        )

    def close(self) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                pass
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                if pipe and not pipe.closed:
                    pipe.close()
            except OSError:
                pass
        self.proc = None

    def __enter__(self) -> "McpClient":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def request(self, method: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any], str, float]:
        if self.proc is None or self.proc.stdin is None or self.proc.stdout is None:
            raise RuntimeError("MCP client process is not running")
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        wire = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")

        t0 = time.perf_counter_ns()
        self.proc.stdin.write(wire)
        self.proc.stdin.flush()
        raw_line = self.proc.stdout.readline()
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0

        if not raw_line:
            err = ""
            if self.proc.stderr is not None:
                err = self.proc.stderr.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"MCP server exited prematurely during '{method}'. stderr={err!r}")

        line_text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        parsed = json.loads(line_text)
        return parsed, line_text, elapsed_ms

    def initialize(self) -> tuple[dict[str, Any], str, float]:
        return self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "fast-nav-bench", "version": "1.0.0"},
            },
        )

    def tools_list(self) -> tuple[dict[str, Any], str, float]:
        return self.request("tools/list", {})

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, str, bool, float]:
        parsed, raw_line, elapsed_ms = self.request(
            "tools/call",
            {"name": name, "arguments": arguments},
        )
        if "error" in parsed:
            raise RuntimeError(f"JSON-RPC error calling {name}: {parsed['error']}")
        result = parsed.get("result", {})
        is_err = bool(result.get("isError", False))
        content = result.get("content", [])
        text = ""
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text = str(content[0].get("text", ""))
        return text, raw_line, is_err, elapsed_ms


def find_cache_db(cache_root: Path) -> Path | None:
    dbs = [p for p in cache_root.rglob("*.db") if p.is_file()]
    if not dbs:
        return None
    dbs.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    return dbs[0]


def measure_db_footprint_kb(db_path: Path | None) -> dict[str, float]:
    if db_path is None or not db_path.exists():
        return {"db_kb": 0.0, "wal_kb": 0.0, "shm_kb": 0.0, "total_kb": 0.0}
    db_b = db_path.stat().st_size if db_path.exists() else 0
    wal_p = db_path.with_name(db_path.name + "-wal")
    shm_p = db_path.with_name(db_path.name + "-shm")
    wal_b = wal_p.stat().st_size if wal_p.exists() else 0
    shm_b = shm_p.stat().st_size if shm_p.exists() else 0
    return {
        "db_kb": round(db_b / 1024.0, 2),
        "wal_kb": round(wal_b / 1024.0, 2),
        "shm_kb": round(shm_b / 1024.0, 2),
        "total_kb": round((db_b + wal_b + shm_b) / 1024.0, 2),
    }


@dataclass
class RepoFixtures:
    indexed_files: int
    indexed_symbols: int
    indexed_refs: int
    total_lines: int
    file_paths: list[str]
    file_discovery_query: str
    file_discovery_ext: str
    locate_symbol: str | None
    large_file: dict[str, Any] | None
    small_file: dict[str, Any] | None
    symbol_refs_candidates: list[str]


def inspect_db_and_select_fixtures(
    db_path: Path,
    repo_root: Path,
    override_symbol: str | None = None,
) -> RepoFixtures:
    """Queries the indexed SQLite DB to dynamically pick representative targets for any repo."""
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        files_rows = cur.execute(
            "SELECT id, path, lang, line_count FROM files ORDER BY path"
        ).fetchall()
        indexed_files = len(files_rows)
        total_lines = sum(int(r[3] or 0) for r in files_rows)
        file_paths = [str(r[1]) for r in files_rows]

        indexed_symbols = int(cur.execute("SELECT COUNT(*) FROM symbols").fetchone()[0])
        indexed_refs = int(cur.execute("SELECT COUNT(*) FROM refs").fetchone()[0])

        # 1. File discovery query: most common source extension (or fallback extension)
        ext_counts: dict[str, int] = {}
        for p in file_paths:
            ext = Path(p).suffix.lower()
            if ext:
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
        code_exts = [(ext, cnt) for ext, cnt in ext_counts.items() if ext in CODE_EXT_PRIORITY]
        if code_exts:
            code_exts.sort(key=lambda x: (-x[1], x[0]))
            chosen_ext = code_exts[0][0]
        elif ext_counts:
            chosen_ext = sorted(ext_counts.items(), key=lambda x: (-x[1], x[0]))[0][0]
        else:
            chosen_ext = ""
        file_query = chosen_ext if chosen_ext else (Path(file_paths[0]).stem[:6] if file_paths else "main")

        # 2. Large file (> 200 lines) + AST symbol inside it
        large_file: dict[str, Any] | None = None
        sym_rows = cur.execute(
            """
            SELECT f.path, f.line_count, s.name, s.kind, s.start_line, s.end_line
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            WHERE (s.end_line - s.start_line) >= 5
            ORDER BY
              CASE WHEN f.line_count > 200 THEN 0 ELSE 1 END,
              CASE WHEN f.line_count BETWEEN 250 AND 1500 THEN 0 ELSE 1 END,
              CASE WHEN (s.end_line - s.start_line) BETWEEN 12 AND 90 THEN 0 ELSE 1 END,
              f.line_count DESC,
              length(s.name) DESC
            LIMIT 25
            """
        ).fetchall()

        for row in sym_rows:
            rel_p = str(row[0])
            full_p = repo_root / rel_p
            if not full_p.is_file():
                continue
            ext = full_p.suffix.lower()
            if ext in CODE_EXT_PRIORITY or large_file is None:
                large_file = {
                    "path": rel_p,
                    "line_count": int(row[1]),
                    "symbol": str(row[2]),
                    "symbol_kind": str(row[3]),
                    "start_line": int(row[4]),
                    "end_line": int(row[5]),
                    "meets_200_line_threshold": int(row[1]) > 200,
                }
                if ext in CODE_EXT_PRIORITY:
                    break

        if large_file is None and files_rows:
            # Fallback when repo has no extracted AST symbols: pick largest file for range slicing
            biggest = max(files_rows, key=lambda r: int(r[3] or 0))
            lc = int(biggest[3] or 0)
            if lc > 0 and (repo_root / str(biggest[1])).is_file():
                s_line = max(1, lc // 4)
                e_line = min(lc, s_line + 39)
                large_file = {
                    "path": str(biggest[1]),
                    "line_count": lc,
                    "symbol": None,
                    "symbol_kind": None,
                    "start_line": s_line,
                    "end_line": e_line,
                    "meets_200_line_threshold": lc > 200,
                }

        # 3. Small file (<= 120 lines) for auto-full mode
        small_file: dict[str, Any] | None = None
        small_candidates = [
            r for r in files_rows if 10 <= int(r[3] or 0) <= 120 and (repo_root / str(r[1])).is_file()
        ]
        if not small_candidates:
            small_candidates = [
                r for r in files_rows if 1 <= int(r[3] or 0) <= 120 and (repo_root / str(r[1])).is_file()
            ]
        if small_candidates:
            small_candidates.sort(
                key=lambda r: (
                    0 if Path(str(r[1])).suffix.lower() in CODE_EXT_PRIORITY else 1,
                    abs(int(r[3] or 0) - 65),
                    str(r[1]),
                )
            )
            chosen_small = small_candidates[0]
            small_file = {
                "path": str(chosen_small[1]),
                "line_count": int(chosen_small[3] or 0),
            }

        # 4. Candidate symbols for `locate` & `symbol_refs`
        ref_candidates_rows = cur.execute(
            """
            SELECT s.name, COUNT(DISTINCT r.file_id) AS ref_files, COUNT(r.symbol_name) AS ref_cnt
            FROM symbols s
            LEFT JOIN refs r ON lower(r.symbol_name) = lower(s.name)
            WHERE length(s.name) >= 5
            GROUP BY lower(s.name)
            ORDER BY ref_files DESC, ref_cnt DESC, length(s.name) DESC
            LIMIT 20
            """
        ).fetchall()

        symbol_candidates: list[str] = []
        seen_low: set[str] = set()

        if override_symbol:
            symbol_candidates.append(override_symbol)
            seen_low.add(override_symbol.lower())

        # Prefer `compute_score` if present (classic multi-context benchmark symbol in FastNavMCP)
        has_compute_score = cur.execute(
            "SELECT name FROM symbols WHERE lower(name) = 'compute_score' LIMIT 1"
        ).fetchone()
        if has_compute_score and "compute_score" not in seen_low:
            symbol_candidates.append(str(has_compute_score[0]))
            seen_low.add("compute_score")

        for r in ref_candidates_rows:
            name = str(r[0])
            if name.lower() not in seen_low and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                symbol_candidates.append(name)
                seen_low.add(name.lower())

        locate_symbol = symbol_candidates[0] if symbol_candidates else None

        return RepoFixtures(
            indexed_files=indexed_files,
            indexed_symbols=indexed_symbols,
            indexed_refs=indexed_refs,
            total_lines=total_lines,
            file_paths=file_paths,
            file_discovery_query=file_query,
            file_discovery_ext=chosen_ext,
            locate_symbol=locate_symbol,
            large_file=large_file,
            small_file=small_file,
            symbol_refs_candidates=symbol_candidates[:12],
        )
    finally:
        conn.close()


def parse_repo_map_shown_files(repo_map_text: str, known_paths: list[str]) -> int:
    """Extracts the number of files displayed in `repo_map` output."""
    m = re.search(r"\bfiles\s*=\s*(\d+)/\d+", repo_map_text) or re.search(r"\bshown\s*=\s*(\d+)", repo_map_text)
    if m:
        return int(m.group(1))
    # Fallback: count distinct indexed paths referenced in output
    shown = 0
    for p in known_paths:
        if p in repo_map_text:
            shown += 1
    return shown


def parse_symbol_refs_output(text: str) -> dict[str, int]:
    """Parses `## DEFS` and `## REFS` TSV sections from `symbol_refs` output."""
    section = ""
    defs_count = 0
    ast_plus_text = 0
    ast_only = 0
    text_only = 0

    for line in text.replace("\r\n", "\n").splitlines():
        if line.startswith("## DEFS"):
            section = "defs"
            continue
        if line.startswith("## REFS"):
            section = "refs"
            continue
        if not line.strip() or line.startswith("PATH\tLINE\t"):
            continue
        cols = line.split("\t")
        if len(cols) < 3:
            continue
        if section == "defs":
            defs_count += 1
        elif section == "refs":
            src = cols[2].strip()
            if src == "ast+text":
                ast_plus_text += 1
            elif src.startswith("ast"):
                ast_only += 1
            else:
                text_only += 1

    pure_ast_refs = ast_plus_text + ast_only
    hybrid_refs = pure_ast_refs + text_only
    return {
        "defs": defs_count,
        "ast_plus_text": ast_plus_text,
        "ast_only": ast_only,
        "text_only": text_only,
        "pure_ast_refs": pure_ast_refs,
        "hybrid_refs": hybrid_refs,
    }


# ---------------------------------------------------------------------------
# Category (a): MCP Boot & Schema Footprint
# ---------------------------------------------------------------------------
def bench_mcp_boot_and_schema(
    binary: Path,
    counter: TokenCounter,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    init_samples: list[float] = []
    server_info: dict[str, Any] = {}
    tools_list_samples: list[float] = []
    tools_array_json = ""
    tools_list_raw_json = ""
    tool_names: list[str] = []

    # Cold process spawn + initialize RTT
    for idx in range(warmup + runs):
        t0 = time.perf_counter_ns()
        with McpClient(binary) as client:
            resp, _raw, _rpc_ms = client.initialize()
            elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
            if idx >= warmup:
                init_samples.append(elapsed_ms)
            if not server_info:
                server_info = resp.get("result", {}).get("serverInfo", {})

    # Warm tools/list RTT + exact schema measurement
    with McpClient(binary) as client:
        client.initialize()
        for idx in range(warmup + runs):
            resp, raw_line, rpc_ms = client.tools_list()
            if idx >= warmup:
                tools_list_samples.append(rpc_ms)
            if not tools_array_json:
                tools = resp.get("result", {}).get("tools", [])
                tool_names = [str(t.get("name", "")) for t in tools if isinstance(t, dict)]
                tools_array_json = json.dumps(tools, separators=(",", ":"), ensure_ascii=False)
                tools_list_raw_json = raw_line

    return {
        "server_info": server_info,
        "tool_count": len(tool_names),
        "tools": tool_names,
        "initialize_cold_ms": compute_stats(init_samples),
        "tools_list_warm_ms": compute_stats(tools_list_samples),
        "schema_tools_array": counter.count(tools_array_json),
        "schema_tools_list_jsonrpc": counter.count(tools_list_raw_json),
    }


# ---------------------------------------------------------------------------
# Category (b): Multi-Repo Indexing & `repo_map` (Cold vs Warm vs DB)
# ---------------------------------------------------------------------------
def bench_repo_map_cold_warm(
    binary: Path,
    repo_root: Path,
    warm_client: McpClient,
    warm_cache_dir: Path,
    counter: TokenCounter,
    warmup: int,
    runs: int,
    cold_runs: int,
) -> tuple[dict[str, Any], RepoFixtures]:
    root_str = str(repo_root)
    cold_samples: list[float] = []
    cold_db_footprint: dict[str, float] = {}
    cold_text_sample = ""
    cold_jsonrpc_sample = ""

    # Cold iterations: each iteration gets a brand-new isolated cache dir
    cold_warmup = min(warmup, 1)
    for idx in range(cold_warmup + cold_runs):
        tmp_cache = Path(tempfile.mkdtemp(prefix="fastnav_bench_cold_"))
        try:
            env = make_isolated_cache_env(tmp_cache)
            with McpClient(binary, env=env) as cold_client:
                cold_client.initialize()
                text, raw_json, is_err, elapsed_ms = cold_client.call_tool(
                    "repo_map",
                    {"root": root_str, "max_tokens": 1024},
                )
                if is_err:
                    raise RuntimeError(f"Cold repo_map failed on {repo_root}: {text}")
            if idx >= cold_warmup:
                cold_samples.append(elapsed_ms)
            if idx == cold_warmup:
                db_p = find_cache_db(tmp_cache)
                cold_db_footprint = measure_db_footprint_kb(db_p)
                cold_text_sample = text
                cold_jsonrpc_sample = raw_json
        finally:
            safe_rmtree(tmp_cache)

    # Warm iterations on dedicated persistent warm client
    warm_samples: list[float] = []
    warm_text_sample = ""
    warm_jsonrpc_sample = ""
    for idx in range(warmup + runs):
        text, raw_json, is_err, elapsed_ms = warm_client.call_tool(
            "repo_map",
            {"root": root_str, "max_tokens": 1024},
        )
        if is_err:
            raise RuntimeError(f"Warm repo_map failed on {repo_root}: {text}")
        if idx >= warmup:
            warm_samples.append(elapsed_ms)
        if idx == warmup:
            warm_text_sample = text
            warm_jsonrpc_sample = raw_json

    warm_db = find_cache_db(warm_cache_dir)
    warm_db_footprint = measure_db_footprint_kb(warm_db)
    if warm_db is None:
        raise RuntimeError(f"Could not locate SQLite cache DB in {warm_cache_dir} for {repo_root}")

    fixtures = inspect_db_and_select_fixtures(warm_db, repo_root)
    shown_files = parse_repo_map_shown_files(warm_text_sample or cold_text_sample, fixtures.file_paths)

    cold_stats = compute_stats(cold_samples)
    warm_stats = compute_stats(warm_samples)
    cold_p50_s = cold_stats["p50_ms"] / 1000.0 if cold_stats["p50_ms"] > 0 else 0.0
    files_per_sec = round(fixtures.indexed_files / cold_p50_s, 1) if cold_p50_s > 0 else 0.0
    speedup = (
        round(cold_stats["p50_ms"] / warm_stats["p50_ms"], 2)
        if warm_stats["p50_ms"] > 0
        else None
    )

    result = {
        "indexed_files": fixtures.indexed_files,
        "shown_files": shown_files,
        "indexed_symbols": fixtures.indexed_symbols,
        "indexed_refs": fixtures.indexed_refs,
        "total_lines": fixtures.total_lines,
        "cold_ms": cold_stats,
        "warm_ms": warm_stats,
        "warm_speedup_x": speedup,
        "cold_throughput_files_per_sec": files_per_sec,
        "db_footprint_cold": cold_db_footprint,
        "db_footprint_warm": warm_db_footprint,
        "output_tokens_text": counter.count(warm_text_sample or cold_text_sample),
        "output_tokens_jsonrpc": counter.count(warm_jsonrpc_sample or cold_jsonrpc_sample),
    }
    return result, fixtures


# ---------------------------------------------------------------------------
# Category (c): File & Symbol Targeting (`locate`) vs Baselines
# ---------------------------------------------------------------------------
def _python_os_walk_files(repo_root: Path, ext_filter: str) -> list[str]:
    matched: list[str] = []
    ext_low = ext_filter.lower()
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS_FALLBACK]
        for fn in filenames:
            if not ext_low or fn.lower().endswith(ext_low):
                rel = os.path.relpath(os.path.join(dirpath, fn), repo_root).replace("\\", "/")
                matched.append(rel)
    matched.sort()
    return matched


def _run_powershell_gci(repo_root: Path, ext_filter: str, timeout_s: float = 15.0) -> dict[str, Any]:
    ps_bin = shutil.which("pwsh") or shutil.which("powershell")
    if not ps_bin:
        return {"available": False, "reason": "powershell_not_found"}
    root_escaped = str(repo_root).replace("'", "''")
    filt = f"*{ext_filter}" if ext_filter else "*"
    filt_escaped = filt.replace("'", "''")
    script = (
        f"Get-ChildItem -LiteralPath '{root_escaped}' -Recurse -File "
        f"-Filter '{filt_escaped}' -ErrorAction SilentlyContinue | "
        f"Select-Object -ExpandProperty FullName"
    )
    return run_cmd_timed([ps_bin, "-NoProfile", "-NonInteractive", "-Command", script], timeout_s=timeout_s)


def bench_locate_and_baselines(
    repo_root: Path,
    warm_client: McpClient,
    fixtures: RepoFixtures,
    counter: TokenCounter,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    root_str = str(repo_root)

    # --- Part C1: File Discovery (`locate(mode="files")` vs `fd` vs PowerShell/os.walk) ---
    file_query = fixtures.file_discovery_query
    file_ext = fixtures.file_discovery_ext
    loc_files_samples: list[float] = []
    loc_files_text = ""
    loc_files_jsonrpc = ""
    for idx in range(warmup + runs):
        text, raw_json, is_err, ms = warm_client.call_tool(
            "locate",
            {"root": root_str, "query": file_query, "mode": "files", "limit": 25},
        )
        if is_err:
            raise RuntimeError(f"locate(files) error on {repo_root}: {text}")
        if idx >= warmup:
            loc_files_samples.append(ms)
        if idx == warmup:
            loc_files_text = text
            loc_files_jsonrpc = raw_json

    locate_files_res = {
        "query": file_query,
        "latency": compute_stats(loc_files_samples),
        "tokens_text": counter.count(loc_files_text),
        "tokens_jsonrpc": counter.count(loc_files_jsonrpc),
    }

    # Optional CLI baseline: `fd` / `fdfind`
    fd_bin = shutil.which("fd") or shutil.which("fdfind")
    if fd_bin:
        fd_cmd = [fd_bin, "--type", "f", "--color", "never"]
        if file_ext:
            fd_cmd.extend(["-e", file_ext.lstrip(".")])
        else:
            fd_cmd.append(file_query)
        fd_cmd.append(root_str)
        fd_samples: list[float] = []
        fd_out = ""
        fd_timed_out = False
        for idx in range(warmup + runs):
            r = run_cmd_timed(fd_cmd, timeout_s=15.0)
            if r["timed_out"]:
                fd_timed_out = True
                break
            if idx >= warmup:
                fd_samples.append(r["elapsed_ms"])
            if idx == warmup:
                fd_out = r["stdout"]
        fd_res: dict[str, Any] = {
            "available": True,
            "binary": Path(fd_bin).name,
            "timed_out": fd_timed_out,
            "latency": compute_stats(fd_samples),
            "tokens": counter.count(fd_out),
            "match_count": len(fd_out.splitlines()),
        }
    else:
        fd_res = {"available": False, "reason": "fd_not_installed"}

    # OS Baseline: PowerShell `Get-ChildItem -Recurse` on Windows; Python `os.walk` everywhere
    os_walk_samples: list[float] = []
    os_walk_out = ""
    for idx in range(warmup + runs):
        t0 = time.perf_counter_ns()
        paths = _python_os_walk_files(repo_root, file_ext)
        ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        if idx >= warmup:
            os_walk_samples.append(ms)
        if idx == warmup:
            os_walk_out = "\n".join(paths) + ("\n" if paths else "")
    os_walk_res = {
        "available": True,
        "prunes_standard_ignored_dirs": True,
        "latency": compute_stats(os_walk_samples),
        "tokens": counter.count(os_walk_out),
        "match_count": len(os_walk_out.splitlines()),
    }

    ps_res: dict[str, Any]
    if os.name == "nt":
        probe = _run_powershell_gci(repo_root, file_ext, timeout_s=15.0)
        if probe.get("available") is False:
            ps_res = probe
        elif probe.get("timed_out"):
            ps_res = {
                "available": True,
                "timed_out": True,
                "respects_gitignore": False,
                "latency": compute_stats([probe["elapsed_ms"]]),
            }
        else:
            # Cap iterations if naive Get-ChildItem is slow (e.g. descending into node_modules)
            eff_warmup = 1 if probe["elapsed_ms"] > 250.0 else warmup
            eff_runs = min(runs, 3) if probe["elapsed_ms"] > 400.0 else runs
            ps_samples: list[float] = []
            ps_out = probe["stdout"]
            ps_timed_out = False
            for idx in range(eff_warmup + eff_runs):
                r = _run_powershell_gci(repo_root, file_ext, timeout_s=15.0)
                if r["timed_out"]:
                    ps_timed_out = True
                    break
                if idx >= eff_warmup:
                    ps_samples.append(r["elapsed_ms"])
                if idx == eff_warmup:
                    ps_out = r["stdout"]
            ps_res = {
                "available": True,
                "respects_gitignore": False,
                "timed_out": ps_timed_out,
                "latency": compute_stats(ps_samples),
                "tokens": counter.count(ps_out),
                "match_count": len(ps_out.splitlines()),
            }
    else:
        ps_res = {"available": False, "reason": "windows_only_baseline"}

    # --- Part C2: Symbol/Literal Search (`locate` modes vs `grep-top-3` vs `read-all`) ---
    query_sym = fixtures.locate_symbol
    if not query_sym:
        # Pick a literal token from the first code file if no AST symbols exist
        query_sym = "import"
        for rel in fixtures.file_paths[:10]:
            p = repo_root / rel
            if p.is_file():
                m = re.search(r"\b[A-Za-z_][A-Za-z0-9_]{5,}\b", p.read_text(encoding="utf-8", errors="ignore"))
                if m:
                    query_sym = m.group(0)
                    break

    locate_modes: dict[str, Any] = {}
    mode_queries = [
        ("symbol", query_sym),
        ("trigram", query_sym),
        ("regex", rf"\b{re.escape(query_sym)}\b"),
        ("auto", query_sym),
    ]
    for mode_name, q_str in mode_queries:
        samples: list[float] = []
        txt_sample = ""
        rpc_sample = ""
        for idx in range(warmup + runs):
            text, raw_json, is_err, ms = warm_client.call_tool(
                "locate",
                {"root": root_str, "query": q_str, "mode": mode_name, "limit": 25},
            )
            if is_err:
                raise RuntimeError(f"locate({mode_name}) failed on {repo_root}: {text}")
            if idx >= warmup:
                samples.append(ms)
            if idx == warmup:
                txt_sample = text
                rpc_sample = raw_json
        hit_lines = max(0, len([ln for ln in txt_sample.splitlines() if ln.strip()]) - 1)
        locate_modes[mode_name] = {
            "query": q_str,
            "hits": hit_lines,
            "latency": compute_stats(samples),
            "tokens_text": counter.count(txt_sample),
            "tokens_jsonrpc": counter.count(rpc_sample),
        }

    # Baseline 1: Naive agent `grep-top-3` (`rg -n` + full read of top 3 matched files)
    rg_bin = shutil.which("rg")
    grep_top3_samples: list[float] = []
    grep_top3_files: list[str] = []
    grep_top3_payload = ""
    grep_engine = "rg" if rg_bin else "python_regex_fallback"

    def _run_grep_top3_once() -> tuple[str, list[str], float]:
        t0 = time.perf_counter_ns()
        matched_files: list[str] = []
        grep_out = ""
        if rg_bin:
            proc = subprocess.run(
                [rg_bin, "-n", "--no-heading", "--color", "never", "-F", query_sym, root_str],
                capture_output=True,
                timeout=20.0,
                check=False,
            )
            grep_out = proc.stdout.decode("utf-8", errors="replace")
            seen_f: set[str] = set()
            for line in grep_out.splitlines():
                # Windows paths contain `C:\...`; split at `:<digits>:`
                m = re.match(r"^(.*?):(\d+):", line)
                if m:
                    fpath = m.group(1)
                    if fpath not in seen_f:
                        seen_f.add(fpath)
                        matched_files.append(fpath)
        else:
            q_low = query_sym.lower()
            lines_acc: list[str] = []
            seen_f = set()
            for rel in fixtures.file_paths:
                fp = repo_root / rel
                try:
                    content = fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for ln_no, ln_txt in enumerate(content.splitlines(), 1):
                    if q_low in ln_txt.lower():
                        lines_acc.append(f"{rel}:{ln_no}:{ln_txt}")
                        if str(fp) not in seen_f:
                            seen_f.add(str(fp))
                            matched_files.append(str(fp))
            grep_out = "\n".join(lines_acc)

        top3 = matched_files[:3]
        chunks = [grep_out]
        for fpath in top3:
            p = Path(fpath)
            if not p.is_absolute():
                p = repo_root / p
            try:
                chunks.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        combined = "\n".join(chunks)
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        return combined, top3, elapsed_ms

    for idx in range(warmup + runs):
        payload, top3, ms = _run_grep_top3_once()
        if idx >= warmup:
            grep_top3_samples.append(ms)
        if idx == warmup:
            grep_top3_payload = payload
            grep_top3_files = [
                os.path.relpath(f, repo_root).replace("\\", "/") if Path(f).is_absolute() else f
                for f in top3
            ]

    grep_top3_tokens = counter.count(grep_top3_payload)

    # Baseline 2: `read-all` (reading all indexed files in the repo)
    read_all_samples: list[float] = []
    read_all_bytes = 0
    read_all_o200k = 0
    read_all_cl100k = 0
    eff_ra_warmup = 1
    eff_ra_runs = min(runs, 5)
    for idx in range(eff_ra_warmup + eff_ra_runs):
        t0 = time.perf_counter_ns()
        parts: list[str] = []
        for rel in fixtures.file_paths:
            fp = repo_root / rel
            try:
                parts.append(fp.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        if idx >= eff_ra_warmup:
            read_all_samples.append(ms)
        if idx == eff_ra_warmup:
            # Count per-file to avoid allocating one giant string in tiktoken on huge repos
            for part in parts:
                c = counter.count(part)
                read_all_bytes += c["bytes"]
                read_all_o200k += c["o200k_base"]
                read_all_cl100k += c["cl100k_base"]

    read_all_tokens = {
        "bytes": read_all_bytes,
        "o200k_base": read_all_o200k,
        "cl100k_base": read_all_cl100k,
    }

    auto_o200k = locate_modes["auto"]["tokens_text"]["o200k_base"]
    sym_o200k = locate_modes["symbol"]["tokens_text"]["o200k_base"]
    auto_rpc_o200k = locate_modes["auto"]["tokens_jsonrpc"]["o200k_base"]

    return {
        "file_discovery": {
            "locate_files": locate_files_res,
            "fd": fd_res,
            "powershell_get_childitem": ps_res,
            "python_os_walk": os_walk_res,
        },
        "symbol_literal_search": {
            "query": query_sym,
            "locate_modes": locate_modes,
            "baseline_grep_top3": {
                "available": True,
                "rg_available": rg_bin is not None,
                "engine": grep_engine,
                "top3_files": grep_top3_files,
                "latency": compute_stats(grep_top3_samples),
                "tokens": grep_top3_tokens,
            },
            "baseline_read_all": {
                "files_read": len(fixtures.file_paths),
                "latency": compute_stats(read_all_samples),
                "tokens": read_all_tokens,
            },
            "savings_vs_grep_top3_pct": {
                "locate_auto_text_o200k": pct_savings(grep_top3_tokens["o200k_base"], auto_o200k),
                "locate_auto_jsonrpc_o200k": pct_savings(grep_top3_tokens["o200k_base"], auto_rpc_o200k),
                "locate_symbol_text_o200k": pct_savings(grep_top3_tokens["o200k_base"], sym_o200k),
            },
            "savings_vs_read_all_pct": {
                "locate_auto_text_o200k": pct_savings(read_all_tokens["o200k_base"], auto_o200k),
                "locate_auto_jsonrpc_o200k": pct_savings(read_all_tokens["o200k_base"], auto_rpc_o200k),
                "locate_symbol_text_o200k": pct_savings(read_all_tokens["o200k_base"], sym_o200k),
            },
        },
    }


# ---------------------------------------------------------------------------
# Category (d): `read_slice` Surgical Slicing vs Full-File Reads
# ---------------------------------------------------------------------------
def bench_read_slice(
    repo_root: Path,
    warm_client: McpClient,
    fixtures: RepoFixtures,
    counter: TokenCounter,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    root_str = str(repo_root)
    result: dict[str, Any] = {}

    # 1. Large file (> 200 lines)
    lf = fixtures.large_file
    if lf is None:
        result["large_file"] = {"available": False, "reason": "no_suitable_file_found"}
    else:
        rel_path = lf["path"]
        full_path = repo_root / rel_path
        full_samples: list[float] = []
        full_content = ""
        for idx in range(warmup + runs):
            t0 = time.perf_counter_ns()
            txt = full_path.read_text(encoding="utf-8", errors="replace")
            ms = (time.perf_counter_ns() - t0) / 1_000_000.0
            if idx >= warmup:
                full_samples.append(ms)
            if idx == warmup:
                full_content = txt
        full_tokens = counter.count(full_content)

        # Symbol slice
        sym_res: dict[str, Any]
        if lf.get("symbol"):
            sym_samples: list[float] = []
            sym_text = ""
            sym_rpc = ""
            for idx in range(warmup + runs):
                text, raw_json, is_err, ms = warm_client.call_tool(
                    "read_slice",
                    {
                        "root": root_str,
                        "targets": [{"path": rel_path, "symbol": lf["symbol"], "context_lines": 2}],
                    },
                )
                if is_err:
                    raise RuntimeError(f"read_slice(symbol) error: {text}")
                if idx >= warmup:
                    sym_samples.append(ms)
                if idx == warmup:
                    sym_text = text
                    sym_rpc = raw_json
            sym_tokens = counter.count(sym_text)
            sym_rpc_tokens = counter.count(sym_rpc)
            sym_res = {
                "available": True,
                "symbol": lf["symbol"],
                "ast_symbol_matched": "[symbol=" in sym_text,
                "lines_returned": max(0, len(sym_text.splitlines()) - 1),
                "latency": compute_stats(sym_samples),
                "tokens_text": sym_tokens,
                "tokens_jsonrpc": sym_rpc_tokens,
                "savings_vs_full_text_o200k_pct": pct_savings(full_tokens["o200k_base"], sym_tokens["o200k_base"]),
                "savings_vs_full_jsonrpc_o200k_pct": pct_savings(
                    full_tokens["o200k_base"], sym_rpc_tokens["o200k_base"]
                ),
            }
        else:
            sym_res = {"available": False, "reason": "no_ast_symbol_in_file"}

        # Line range slice
        s_line = int(lf["start_line"])
        e_line = min(int(lf["line_count"]), max(int(lf["end_line"]), s_line + 25))
        if e_line - s_line > 60:
            e_line = s_line + 40
        rng_samples: list[float] = []
        rng_text = ""
        rng_rpc = ""
        for idx in range(warmup + runs):
            text, raw_json, is_err, ms = warm_client.call_tool(
                "read_slice",
                {
                    "root": root_str,
                    "targets": [{"path": rel_path, "start_line": s_line, "end_line": e_line}],
                },
            )
            if is_err:
                raise RuntimeError(f"read_slice(range) error: {text}")
            if idx >= warmup:
                rng_samples.append(ms)
            if idx == warmup:
                rng_text = text
                rng_rpc = raw_json
        rng_tokens = counter.count(rng_text)
        rng_rpc_tokens = counter.count(rng_rpc)

        result["large_file"] = {
            "available": True,
            "path": rel_path,
            "total_lines": lf["line_count"],
            "meets_200_line_threshold": lf["meets_200_line_threshold"],
            "full_file_baseline": {
                "latency": compute_stats(full_samples),
                "tokens": full_tokens,
            },
            "symbol_slice": sym_res,
            "range_slice": {
                "start_line": s_line,
                "end_line": e_line,
                "range_tag_verified": "[range]" in rng_text,
                "lines_returned": max(0, len(rng_text.splitlines()) - 1),
                "latency": compute_stats(rng_samples),
                "tokens_text": rng_tokens,
                "tokens_jsonrpc": rng_rpc_tokens,
                "savings_vs_full_text_o200k_pct": pct_savings(full_tokens["o200k_base"], rng_tokens["o200k_base"]),
                "savings_vs_full_jsonrpc_o200k_pct": pct_savings(
                    full_tokens["o200k_base"], rng_rpc_tokens["o200k_base"]
                ),
            },
        }

    # 2. Small file (<= 120 lines, `auto-full`)
    sf = fixtures.small_file
    if sf is None:
        result["small_file_auto_full"] = {"available": False, "reason": "no_file_le_120_lines"}
    else:
        rel_path = sf["path"]
        full_path = repo_root / rel_path
        full_samples = []
        full_content = ""
        for idx in range(warmup + runs):
            t0 = time.perf_counter_ns()
            txt = full_path.read_text(encoding="utf-8", errors="replace")
            ms = (time.perf_counter_ns() - t0) / 1_000_000.0
            if idx >= warmup:
                full_samples.append(ms)
            if idx == warmup:
                full_content = txt
        full_tokens = counter.count(full_content)

        auto_samples: list[float] = []
        auto_text = ""
        auto_rpc = ""
        for idx in range(warmup + runs):
            text, raw_json, is_err, ms = warm_client.call_tool(
                "read_slice",
                {"root": root_str, "targets": [{"path": rel_path}]},
            )
            if is_err:
                raise RuntimeError(f"read_slice(auto-full) error: {text}")
            if idx >= warmup:
                auto_samples.append(ms)
            if idx == warmup:
                auto_text = text
                auto_rpc = raw_json
        auto_tokens = counter.count(auto_text)
        auto_rpc_tokens = counter.count(auto_rpc)

        result["small_file_auto_full"] = {
            "available": True,
            "path": rel_path,
            "total_lines": sf["line_count"],
            "auto_full_tag_verified": "[full<=120L]" in auto_text,
            "full_file_baseline": {
                "latency": compute_stats(full_samples),
                "tokens": full_tokens,
            },
            "read_slice_auto_full": {
                "latency": compute_stats(auto_samples),
                "tokens_text": auto_tokens,
                "tokens_jsonrpc": auto_rpc_tokens,
            },
        }

    return result


# ---------------------------------------------------------------------------
# Category (e): `symbol_refs` Hybrid Recall (AST + Trigram vs Pure AST)
# ---------------------------------------------------------------------------
def bench_symbol_refs(
    repo_root: Path,
    warm_client: McpClient,
    fixtures: RepoFixtures,
    counter: TokenCounter,
    warmup: int,
    runs: int,
    override_symbol: str | None = None,
) -> dict[str, Any]:
    root_str = str(repo_root)
    candidates = list(fixtures.symbol_refs_candidates)
    if override_symbol and override_symbol not in candidates:
        candidates.insert(0, override_symbol)

    if not candidates:
        return {"available": False, "reason": "no_ast_symbols_indexed"}

    # Probe candidates to pick the best multi-context symbol (unless explicit override given)
    chosen_sym = override_symbol
    if chosen_sym is None:
        best_score = (-1, -1, -1)
        best_sym = candidates[0]
        for cand in candidates:
            text, _raw, is_err, _ms = warm_client.call_tool(
                "symbol_refs",
                {"root": root_str, "symbol": cand, "limit": 50},
            )
            if is_err:
                continue
            counts = parse_symbol_refs_output(text)
            # Prioritize symbols that exercise BOTH AST and text-only (comments/strings/XAML/docs)
            both_present = 1 if (counts["pure_ast_refs"] > 0 and counts["text_only"] > 0) else 0
            score = (
                1 if cand.lower() == "compute_score" and counts["hybrid_refs"] > 0 else 0,
                both_present,
                counts["text_only"],
                counts["hybrid_refs"],
            )
            if score > best_score:
                best_score = score
                best_sym = cand
        chosen_sym = best_sym

    samples: list[float] = []
    out_text = ""
    out_rpc = ""
    for idx in range(warmup + runs):
        text, raw_json, is_err, ms = warm_client.call_tool(
            "symbol_refs",
            {"root": root_str, "symbol": chosen_sym, "limit": 50},
        )
        if is_err:
            raise RuntimeError(f"symbol_refs error on {repo_root} ({chosen_sym}): {text}")
        if idx >= warmup:
            samples.append(ms)
        if idx == warmup:
            out_text = text
            out_rpc = raw_json

    counts = parse_symbol_refs_output(out_text)
    extra_pct: float | None = None
    if counts["pure_ast_refs"] > 0:
        extra_pct = round((counts["text_only"] / counts["pure_ast_refs"]) * 100.0, 2)

    return {
        "available": True,
        "symbol": chosen_sym,
        "defs": counts["defs"],
        "ast_plus_text_refs": counts["ast_plus_text"],
        "ast_only_refs": counts["ast_only"],
        "text_only_refs": counts["text_only"],
        "pure_ast_refs_total": counts["pure_ast_refs"],
        "hybrid_refs_total": counts["hybrid_refs"],
        "extra_recall_over_pure_ast_pct": extra_pct,
        "latency": compute_stats(samples),
        "tokens_text": counter.count(out_text),
        "tokens_jsonrpc": counter.count(out_rpc),
    }


# ---------------------------------------------------------------------------
# Category (f): `git_focus` vs `git status + git diff + git log -n 5`
# ---------------------------------------------------------------------------
def bench_git_focus(
    repo_root: Path,
    warm_client: McpClient,
    counter: TokenCounter,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    git_bin = shutil.which("git")
    if not git_bin:
        return {"available": False, "reason": "git_not_installed"}
    if not (repo_root / ".git").exists():
        return {"available": False, "reason": "not_a_git_repo"}

    root_str = str(repo_root)
    gf_samples: list[float] = []
    gf_text = ""
    gf_rpc = ""
    for idx in range(warmup + runs):
        text, raw_json, is_err, ms = warm_client.call_tool("git_focus", {"root": root_str})
        if is_err:
            raise RuntimeError(f"git_focus error on {repo_root}: {text}")
        if idx >= warmup:
            gf_samples.append(ms)
        if idx == warmup:
            gf_text = text
            gf_rpc = raw_json

    base_samples: list[float] = []
    base_combined = ""
    diff_non_empty = False
    for idx in range(warmup + runs):
        t0 = time.perf_counter_ns()
        r_status = subprocess.run([git_bin, "status"], cwd=root_str, capture_output=True, check=False)
        r_diff = subprocess.run([git_bin, "diff"], cwd=root_str, capture_output=True, check=False)
        r_log = subprocess.run([git_bin, "log", "-n", "5"], cwd=root_str, capture_output=True, check=False)
        ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        if idx >= warmup:
            base_samples.append(ms)
        if idx == warmup:
            s_out = r_status.stdout.decode("utf-8", errors="replace")
            d_out = r_diff.stdout.decode("utf-8", errors="replace")
            l_out = r_log.stdout.decode("utf-8", errors="replace")
            diff_non_empty = bool(d_out.strip())
            base_combined = f"=== git status ===\n{s_out}\n=== git diff ===\n{d_out}\n=== git log -n 5 ===\n{l_out}"

    gf_tokens = counter.count(gf_text)
    gf_rpc_tokens = counter.count(gf_rpc)
    base_tokens = counter.count(base_combined)
    gf_stats = compute_stats(gf_samples)
    base_stats = compute_stats(base_samples)

    return {
        "available": True,
        "working_tree_has_unstaged_diff": diff_non_empty,
        "git_focus": {
            "latency": gf_stats,
            "tokens_text": gf_tokens,
            "tokens_jsonrpc": gf_rpc_tokens,
        },
        "baseline_git_status_diff_log5": {
            "latency": base_stats,
            "tokens": base_tokens,
        },
        "savings_text_o200k_pct": pct_savings(base_tokens["o200k_base"], gf_tokens["o200k_base"]),
        "savings_jsonrpc_o200k_pct": pct_savings(base_tokens["o200k_base"], gf_rpc_tokens["o200k_base"]),
        "latency_speedup_x": (
            round(base_stats["p50_ms"] / gf_stats["p50_ms"], 2) if gf_stats["p50_ms"] > 0 else None
        ),
    }


# ---------------------------------------------------------------------------
# Category (g): Cross-Agent Token Shield Layers
# ---------------------------------------------------------------------------
def bench_token_shield_static(counter: TokenCounter) -> dict[str, Any]:
    if not RULES_FILE.is_file():
        return {"available": False, "reason": f"rules_file_missing:{RULES_FILE}"}

    def _read_norm() -> str:
        return RULES_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip()

    first = _read_norm()
    time.sleep(0.02)
    second = _read_norm()

    sha1 = hashlib.sha256(first.encode("utf-8")).hexdigest()
    sha2 = hashlib.sha256(second.encode("utf-8")).hexdigest()

    dynamic_hits: list[dict[str, str]] = []
    for label, pat in DYNAMIC_PATTERNS:
        for m in pat.finditer(first):
            dynamic_hits.append({"kind": label, "match": m.group(0)})

    lines = first.splitlines()
    return {
        "available": True,
        "path": "rules/TOKEN_SHIELD.md",
        "line_count": len(lines),
        "within_45_line_budget": len(lines) <= 45,
        "tokens": counter.count(first),
        "sha256_call_1": sha1,
        "sha256_call_2": sha2,
        "sha256_identical": sha1 == sha2,
        "zero_dynamic_markers": len(dynamic_hits) == 0,
        "dynamic_marker_hits": dynamic_hits,
    }


def bench_claude_hooks(
    optimized_repo: Path,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    if not HOOK_SCRIPT.is_file():
        return {"available": False, "reason": f"hook_script_missing:{HOOK_SCRIPT}"}

    py_env = os.environ.copy()
    py_env["PYTHONUTF8"] = "1"
    py_env["PYTHONIOENCODING"] = "utf-8"

    # Never mutate the repo during SessionStart benchmark: verify TOKEN_SHIELD_START exists,
    # otherwise use an isolated pre-optimized TempDir.
    has_marker = False
    for rel in ("AGENTS.md", ".agents/AGENTS.md", "CLAUDE.md", ".agents/rules/token-shield.md"):
        p = optimized_repo / rel
        if p.is_file() and "<!-- TOKEN_SHIELD_START -->" in p.read_text(encoding="utf-8", errors="ignore"):
            has_marker = True
            break

    temp_opt_dir: Path | None = None
    if has_marker:
        session_cwd = optimized_repo
        session_target_mode = "real_optimized_repo"
    else:
        temp_opt_dir = Path(tempfile.mkdtemp(prefix="fastnav_bench_hook_"))
        (temp_opt_dir / "AGENTS.md").write_text(
            "<!-- TOKEN_SHIELD_START -->\nstatic\n<!-- TOKEN_SHIELD_END -->\n",
            encoding="utf-8",
        )
        session_cwd = temp_opt_dir
        session_target_mode = "temp_preoptimized_dir"

    try:
        # 1. SessionStart (already optimized -> fast no-op)
        ss_payload = json.dumps({"cwd": str(session_cwd)}).encode("utf-8")
        ss_samples: list[float] = []
        ss_exit_codes: list[int] = []
        for idx in range(warmup + runs):
            r = run_cmd_timed(
                [sys.executable, str(HOOK_SCRIPT), "--event", "SessionStart"],
                env=py_env,
                stdin_bytes=ss_payload,
            )
            if idx >= warmup:
                ss_samples.append(r["elapsed_ms"])
                ss_exit_codes.append(r["returncode"])

        # 2. PreToolUse (simple safe command -> rewritten to `rtk ...` if rtk is installed)
        rtk_present = bool(shutil.which("rtk") or shutil.which("rtk.exe"))
        simple_payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git status"}}
        ).encode("utf-8")
        simple_samples: list[float] = []
        simple_stdout = ""
        simple_rc = 0
        for idx in range(warmup + runs):
            r = run_cmd_timed(
                [sys.executable, str(HOOK_SCRIPT), "--event", "PreToolUse"],
                env=py_env,
                stdin_bytes=simple_payload,
            )
            if idx >= warmup:
                simple_samples.append(r["elapsed_ms"])
            if idx == warmup:
                simple_stdout = r["stdout"].strip()
                simple_rc = r["returncode"]

        rewritten_cmd: str | None = None
        if simple_stdout:
            try:
                parsed = json.loads(simple_stdout)
                rewritten_cmd = (
                    parsed.get("hookSpecificOutput", {})
                    .get("updatedInput", {})
                    .get("command")
                )
            except json.JSONDecodeError:
                rewritten_cmd = None

        # 3. PreToolUse (complex piped command -> ignored fail-open)
        complex_payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git status | grep modified"}}
        ).encode("utf-8")
        complex_samples: list[float] = []
        complex_stdout = ""
        complex_rc = 0
        for idx in range(warmup + runs):
            r = run_cmd_timed(
                [sys.executable, str(HOOK_SCRIPT), "--event", "PreToolUse"],
                env=py_env,
                stdin_bytes=complex_payload,
            )
            if idx >= warmup:
                complex_samples.append(r["elapsed_ms"])
            if idx == warmup:
                complex_stdout = r["stdout"].strip()
                complex_rc = r["returncode"]

        return {
            "available": True,
            "script": "scripts/claude_pretool_optimizer.py",
            "rtk_installed_on_path": rtk_present,
            "session_start_already_optimized": {
                "target_mode": session_target_mode,
                "all_exit_zero": all(rc == 0 for rc in ss_exit_codes),
                "latency": compute_stats(ss_samples),
            },
            "pretool_simple_command": {
                "input_command": "git status",
                "exit_code": simple_rc,
                "rewritten_command": rewritten_cmd,
                "rewrite_verified": (rewritten_cmd == "rtk git status") if rtk_present else (rewritten_cmd is None),
                "latency": compute_stats(simple_samples),
            },
            "pretool_complex_piped_command": {
                "input_command": "git status | grep modified",
                "exit_code": complex_rc,
                "ignored_fail_open": (complex_rc == 0 and complex_stdout == ""),
                "latency": compute_stats(complex_samples),
            },
        }
    finally:
        if temp_opt_dir is not None:
            safe_rmtree(temp_opt_dir)


def bench_rtk_cli(
    git_repo: Path | None,
    code_repo: Path,
    counter: TokenCounter,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    """
    Benchmarks `rtk` compression and empirical fail-open behavior.
    SAFETY (Windows): NEVER invokes `rtk tree`, `rtk find`, or `rtk wc`.
    """
    rtk_bin = shutil.which("rtk") or shutil.which("rtk.exe")
    if not rtk_bin:
        return {"available": False, "reason": "rtk_not_installed"}

    git_bin = shutil.which("git")
    comparisons: list[dict[str, Any]] = []

    def _bench_pair(label: str, raw_cmd: list[str], rtk_cmd: list[str], cwd: Path) -> dict[str, Any]:
        raw_samples: list[float] = []
        rtk_samples: list[float] = []
        raw_out = ""
        rtk_out = ""
        raw_rc = 0
        rtk_rc = 0
        eff_runs = min(runs, 10)
        eff_warmup = min(warmup, 2)
        for idx in range(eff_warmup + eff_runs):
            r1 = run_cmd_timed(raw_cmd, cwd=cwd, timeout_s=15.0)
            r2 = run_cmd_timed(rtk_cmd, cwd=cwd, timeout_s=15.0)
            if idx >= eff_warmup:
                raw_samples.append(r1["elapsed_ms"])
                rtk_samples.append(r2["elapsed_ms"])
            if idx == eff_warmup:
                raw_out = r1["stdout"]
                rtk_out = r2["stdout"]
                raw_rc = r1["returncode"]
                rtk_rc = r2["returncode"]
        raw_tok = counter.count(raw_out)
        rtk_tok = counter.count(rtk_out)
        raw_disp = ["git" if Path(raw_cmd[0]).stem.lower() == "git" else raw_cmd[0], *raw_cmd[1:]]
        rtk_disp = ["rtk", *rtk_cmd[1:]]
        return {
            "name": label,
            "raw_command": " ".join(raw_disp),
            "rtk_command": " ".join(rtk_disp),
            "raw_returncode": raw_rc,
            "rtk_returncode": rtk_rc,
            "raw_latency": compute_stats(raw_samples),
            "rtk_latency": compute_stats(rtk_samples),
            "raw_tokens": raw_tok,
            "rtk_tokens": rtk_tok,
            "savings_o200k_pct": pct_savings(raw_tok["o200k_base"], rtk_tok["o200k_base"]),
        }

    if git_bin and git_repo and (git_repo / ".git").exists():
        comparisons.append(
            _bench_pair(
                "git_log_20",
                [git_bin, "log", "-n", "20"],
                [rtk_bin, "git", "log", "-n", "20"],
                git_repo,
            )
        )
        comparisons.append(
            _bench_pair(
                "git_status",
                [git_bin, "status"],
                [rtk_bin, "git", "status"],
                git_repo,
            )
        )

    # `rtk ls` vs platform native listing (NEVER `rtk tree`, `rtk find`, or `rtk wc`)
    ls_bin = shutil.which("ls")
    if os.name == "nt":
        raw_ls_cmd = ["cmd", "/c", "dir", "/a"]
    elif ls_bin:
        raw_ls_cmd = [ls_bin, "-la"]
    else:
        raw_ls_cmd = []

    if raw_ls_cmd:
        comparisons.append(
            _bench_pair(
                "ls",
                raw_ls_cmd,
                [rtk_bin, "ls"],
                code_repo,
            )
        )

    # Empirical fail-open test: guaranteed failing git command must preserve exit != 0 and error text
    fail_open: dict[str, Any]
    if git_bin and git_repo and (git_repo / ".git").exists():
        bad_ref = "__fastnav_nonexistent_ref_failopen_check__"
        raw_fail = run_cmd_timed([git_bin, "rev-parse", "--verify", bad_ref], cwd=git_repo)
        rtk_fail = run_cmd_timed([rtk_bin, "git", "rev-parse", "--verify", bad_ref], cwd=git_repo)
        raw_err_text = (raw_fail["stderr"] + "\n" + raw_fail["stdout"]).strip()
        rtk_err_text = (rtk_fail["stderr"] + "\n" + rtk_fail["stdout"]).strip()
        exit_preserved = (raw_fail["returncode"] != 0) and (rtk_fail["returncode"] != 0)
        error_preserved = bool(rtk_err_text) and (
            "fatal" in rtk_err_text.lower()
            or "error" in rtk_err_text.lower()
            or bad_ref in rtk_err_text
            or "revision" in rtk_err_text.lower()
        )
        fail_open = {
            "available": True,
            "command": f"git rev-parse --verify {bad_ref}",
            "raw_returncode": raw_fail["returncode"],
            "rtk_returncode": rtk_fail["returncode"],
            "raw_stderr_chars": len(raw_fail["stderr"]),
            "rtk_stderr_chars": len(rtk_fail["stderr"]),
            "rtk_combined_error_chars": len(rtk_err_text),
            "exit_code_preserved": exit_preserved,
            "error_output_preserved": error_preserved,
            "fail_open_passed": exit_preserved and error_preserved,
        }
    else:
        fail_open = {"available": False, "reason": "no_git_repo_for_fail_open_test"}

    return {
        "available": True,
        "binary": Path(rtk_bin).name.lower(),
        "windows_collision_commands_skipped": ["rtk tree", "rtk find", "rtk wc"],
        "comparisons": comparisons,
        "fail_open_test": fail_open,
    }


def bench_ensure_project_optimized(
    warm_client: McpClient,
    target_repo: Path,
    warmup: int,
    runs: int,
) -> dict[str, Any]:
    # 1. Cold apply=true on fresh TempDir + idempotency check
    cold_samples: list[float] = []
    idempotent_verified = True
    existing_rules_preserved = True

    cold_warmup = min(warmup, 2)
    for idx in range(cold_warmup + runs):
        tmp_proj = Path(tempfile.mkdtemp(prefix="fastnav_bench_opt_"))
        try:
            (tmp_proj / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
            (tmp_proj / "src").mkdir()
            (tmp_proj / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
            (tmp_proj / "CLAUDE.md").write_text("# Existing Custom Rule\nKeep this verbatim.\n", encoding="utf-8")

            text, _raw, is_err, ms = warm_client.call_tool(
                "ensure_project_optimized",
                {"root": str(tmp_proj), "apply": True},
            )
            if is_err:
                raise RuntimeError(f"ensure_project_optimized cold apply failed: {text}")
            if idx >= cold_warmup:
                cold_samples.append(ms)

            if idx == cold_warmup:
                claude_after_1 = (tmp_proj / "CLAUDE.md").read_text(encoding="utf-8")
                shield_after_1 = (tmp_proj / ".agents" / "rules" / "token-shield.md").read_text(encoding="utf-8")
                cursor_after_1 = (tmp_proj / ".cursor" / "rules" / "token-shield.mdc").read_text(encoding="utf-8")
                existing_rules_preserved = (
                    "Keep this verbatim." in claude_after_1
                    and claude_after_1.count("<!-- TOKEN_SHIELD_START -->") == 1
                    and shield_after_1.count("<!-- TOKEN_SHIELD_START -->") == 1
                    and cursor_after_1.count("<!-- TOKEN_SHIELD_START -->") == 1
                )
                # Second call must be 100% idempotent
                _text2, _raw2, is_err2, _ms2 = warm_client.call_tool(
                    "ensure_project_optimized",
                    {"root": str(tmp_proj), "apply": True},
                )
                claude_after_2 = (tmp_proj / "CLAUDE.md").read_text(encoding="utf-8")
                shield_after_2 = (tmp_proj / ".agents" / "rules" / "token-shield.md").read_text(encoding="utf-8")
                cursor_after_2 = (tmp_proj / ".cursor" / "rules" / "token-shield.mdc").read_text(encoding="utf-8")
                idempotent_verified = (
                    (not is_err2)
                    and claude_after_1 == claude_after_2
                    and shield_after_1 == shield_after_2
                    and cursor_after_1 == cursor_after_2
                )
        finally:
            safe_rmtree(tmp_proj)

    # 2. Warm dry-run check (`apply=false`) on real target repo
    warm_samples: list[float] = []
    for idx in range(warmup + runs):
        text, _raw, is_err, ms = warm_client.call_tool(
            "ensure_project_optimized",
            {"root": str(target_repo), "apply": False},
        )
        if is_err:
            raise RuntimeError(f"ensure_project_optimized warm check failed: {text}")
        if idx >= warmup:
            warm_samples.append(ms)

    return {
        "cold_apply_tempdir": {
            "latency": compute_stats(cold_samples),
            "existing_rules_preserved": existing_rules_preserved,
            "idempotent_second_call": idempotent_verified,
        },
        "warm_check_apply_false": {
            "target_repo": target_repo.name,
            "latency": compute_stats(warm_samples),
        },
    }


# ---------------------------------------------------------------------------
# Markdown Report Rendering (`benchmarks/RESULTS.md`)
# ---------------------------------------------------------------------------
def _fmt_ms(stats: dict[str, Any] | None) -> str:
    if not stats or stats.get("n", 0) == 0:
        return "n/a"
    return f"{stats['p50_ms']:.2f} ms (p95: {stats['p95_ms']:.2f} ms)"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"-{val:.1f}%" if val >= 0 else f"+{abs(val):.1f}%"


def render_markdown_report(report: dict[str, Any]) -> str:
    meta = report["meta"]
    boot = report["mcp_boot_and_schema"]
    repos = report["repos"]
    shield = report["token_shield_layers"]

    lines: list[str] = []
    lines.append("# FastNavMCP — Measured Benchmark Results")
    lines.append("")
    lines.append(
        "> Generated automatically by `benchmarks/run_benchmarks.py`. "
        "Zero synthetic or extrapolated numbers; all values were measured directly on this machine."
    )
    lines.append("")

    # Environment Metadata
    lines.append("## Environment & Methodology")
    lines.append("")
    lines.append("| Parameter | Value |")
    lines.append("| --- | --- |")
    lines.append(f"| Timestamp (UTC) | `{meta['timestamp_utc']}` |")
    lines.append(f"| OS / Platform | `{meta['os']}` (`{meta['platform']}`) |")
    lines.append(f"| CPU | `{meta['cpu']}` |")
    lines.append(f"| Python | `{meta['python_version']}` |")
    lines.append(f"| `fast-nav-mcp` Version | `{boot['server_info'].get('version', 'unknown')}` |")
    lines.append(f"| Tokenizer Mode | `{meta['tokenizer_mode']}` |")
    lines.append(f"| Iterations | warmup=`{meta['warmup']}`, warm runs=`{meta['runs']}`, cold runs=`{meta['cold_runs']}` |")
    tools_avail = ", ".join(f"`{k}`={'yes' if v else 'no'}" for k, v in meta["optional_cli_tools"].items())
    lines.append(f"| Optional CLI Tools | {tools_avail} |")
    lines.append("")

    # (a) MCP Boot & Schema Footprint
    lines.append("## 1. MCP Boot & Schema Footprint")
    lines.append("")
    s_arr = boot["schema_tools_array"]
    s_rpc = boot["schema_tools_list_jsonrpc"]
    lines.append("| Metric | Min | p50 | Mean | p95 | Footprint (`o200k` / `cl100k` / bytes) |")
    lines.append("| --- | ---: | ---: | ---: | ---: | --- |")
    ib = boot["initialize_cold_ms"]
    tl = boot["tools_list_warm_ms"]
    lines.append(
        f"| `initialize` (cold spawn + handshake) | {ib['min_ms']:.2f} ms | **{ib['p50_ms']:.2f} ms** | "
        f"{ib['mean_ms']:.2f} ms | {ib['p95_ms']:.2f} ms | — |"
    )
    lines.append(
        f"| `tools/list` ({boot['tool_count']} tools, warm) | {tl['min_ms']:.2f} ms | **{tl['p50_ms']:.2f} ms** | "
        f"{tl['mean_ms']:.2f} ms | {tl['p95_ms']:.2f} ms | "
        f"array: **{s_arr['o200k_base']}** / {s_arr['cl100k_base']} tok ({s_arr['bytes']} B)<br>"
        f"JSON-RPC: **{s_rpc['o200k_base']}** / {s_rpc['cl100k_base']} tok ({s_rpc['bytes']} B) |"
    )
    lines.append("")

    # (b) Multi-Repo Indexing & repo_map
    lines.append("## 2. Multi-Repo Indexing & `repo_map` (Cold vs Warm vs SQLite WAL)")
    lines.append("")
    lines.append(
        "| Repo | Files (indexed / shown) | Symbols | Cold p50 / p95 | Warm p50 / p95 | Speedup | "
        "Cold Throughput | SQLite WAL DB | `repo_map` Tokens (`o200k` text / JSON-RPC) |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, data in repos.items():
        if not data.get("available"):
            lines.append(f"| `{name}` | — | — | unavailable (`{data.get('reason')}`) | — | — | — | — | — |")
            continue
        rm = data["repo_map"]
        db_kb = rm["db_footprint_warm"]["total_kb"] or rm["db_footprint_cold"]["total_kb"]
        spd = f"{rm['warm_speedup_x']}x" if rm.get("warm_speedup_x") else "n/a"
        lines.append(
            f"| `{name}` | {rm['indexed_files']} / {rm['shown_files']} | {rm['indexed_symbols']} | "
            f"{rm['cold_ms']['p50_ms']:.2f} / {rm['cold_ms']['p95_ms']:.2f} ms | "
            f"**{rm['warm_ms']['p50_ms']:.2f}** / {rm['warm_ms']['p95_ms']:.2f} ms | {spd} | "
            f"{rm['cold_throughput_files_per_sec']:.0f} files/s | {db_kb:.1f} KB | "
            f"{rm['output_tokens_text']['o200k_base']} / {rm['output_tokens_jsonrpc']['o200k_base']} |"
        )
    lines.append("")

    # (c) File & Symbol Targeting
    lines.append("## 3. File & Symbol Targeting (`locate`) vs Baselines")
    lines.append("")
    lines.append("### 3a. File Discovery (`locate(mode=\"files\")` vs `fd` vs PowerShell / `os.walk`)")
    lines.append("")
    lines.append("| Repo | Query | `locate(files)` p50 / p95 | `fd` p50 / p95 | PowerShell `Get-ChildItem` | Python `os.walk` |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: |")
    for name, data in repos.items():
        if not data.get("available"):
            continue
        fd_sec = data["locate_vs_baselines"]["file_discovery"]
        lf = fd_sec["locate_files"]
        fd_str = _fmt_ms(fd_sec["fd"]["latency"]) if fd_sec["fd"].get("available") else "n/a (absent)"
        ps = fd_sec["powershell_get_childitem"]
        if not ps.get("available"):
            ps_str = f"n/a ({ps.get('reason', 'n/a')})"
        elif ps.get("timed_out"):
            ps_str = "timeout (>15s)"
        else:
            ps_str = _fmt_ms(ps["latency"])
        ow_str = _fmt_ms(fd_sec["python_os_walk"]["latency"])
        lines.append(
            f"| `{name}` | `{lf['query']}` | **{_fmt_ms(lf['latency'])}** | {fd_str} | {ps_str} | {ow_str} |"
        )
    lines.append("")

    lines.append("### 3b. Symbol / Literal Search (`locate` vs Naive `grep-top-3` vs `read-all`)")
    lines.append("")
    lines.append(
        "| Repo | Query | `locate(symbol)` p50 (tok) | `locate(trigram)` p50 (tok) | "
        "`locate(regex)` p50 (tok) | `locate(auto)` p50 (tok) | `grep-top-3` p50 (tok) | "
        "`read-all` tok | Savings (`auto` vs `grep-top-3` / `read-all`) |"
    )
    lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, data in repos.items():
        if not data.get("available"):
            continue
        sl = data["locate_vs_baselines"]["symbol_literal_search"]
        m = sl["locate_modes"]
        gt3 = sl["baseline_grep_top3"]
        ra = sl["baseline_read_all"]
        sav_gt3 = _fmt_pct(sl["savings_vs_grep_top3_pct"]["locate_auto_text_o200k"])
        sav_ra = _fmt_pct(sl["savings_vs_read_all_pct"]["locate_auto_text_o200k"])
        lines.append(
            f"| `{name}` | `{sl['query']}` | "
            f"{m['symbol']['latency']['p50_ms']:.2f} ms ({m['symbol']['tokens_text']['o200k_base']}) | "
            f"{m['trigram']['latency']['p50_ms']:.2f} ms ({m['trigram']['tokens_text']['o200k_base']}) | "
            f"{m['regex']['latency']['p50_ms']:.2f} ms ({m['regex']['tokens_text']['o200k_base']}) | "
            f"**{m['auto']['latency']['p50_ms']:.2f} ms** ({m['auto']['tokens_text']['o200k_base']}) | "
            f"{gt3['latency']['p50_ms']:.2f} ms ({gt3['tokens']['o200k_base']:,}) | "
            f"{ra['tokens']['o200k_base']:,} | **{sav_gt3}** / **{sav_ra}** |"
        )
    lines.append("")

    # (d) read_slice
    lines.append("## 4. `read_slice` Surgical Slicing vs Full-File Reads")
    lines.append("")
    lines.append(
        "| Repo | Large File (lines) | Full File (`o200k`) | `read_slice(symbol)` p50 / tok / savings | "
        "`read_slice(range)` p50 / tok / savings | Small File `auto-full` (<=120L) |"
    )
    lines.append("| --- | --- | ---: | --- | --- | --- |")
    for name, data in repos.items():
        if not data.get("available"):
            continue
        rs = data["read_slice"]
        lf = rs["large_file"]
        sf = rs["small_file_auto_full"]
        if not lf.get("available"):
            lf_col = "n/a"
            full_tok_col = "n/a"
            sym_col = "n/a"
            rng_col = "n/a"
        else:
            lf_col = f"`{lf['path']}` ({lf['total_lines']}L)"
            full_tok_col = f"{lf['full_file_baseline']['tokens']['o200k_base']:,}"
            ss = lf["symbol_slice"]
            if ss.get("available"):
                sym_col = (
                    f"{ss['latency']['p50_ms']:.2f} ms / {ss['tokens_text']['o200k_base']} tok / "
                    f"**{_fmt_pct(ss['savings_vs_full_text_o200k_pct'])}**"
                )
            else:
                sym_col = f"n/a ({ss.get('reason')})"
            rg = lf["range_slice"]
            rng_col = (
                f"{rg['latency']['p50_ms']:.2f} ms / {rg['tokens_text']['o200k_base']} tok / "
                f"**{_fmt_pct(rg['savings_vs_full_text_o200k_pct'])}**"
            )
        if sf.get("available"):
            sf_col = (
                f"`{sf['path']}` ({sf['total_lines']}L, tag={sf['auto_full_tag_verified']}, "
                f"{sf['read_slice_auto_full']['latency']['p50_ms']:.2f} ms)"
            )
        else:
            sf_col = "n/a"
        lines.append(f"| `{name}` | {lf_col} | {full_tok_col} | {sym_col} | {rng_col} | {sf_col} |")
    lines.append("")

    # (e) symbol_refs
    lines.append("## 5. `symbol_refs` Hybrid Recall (AST + Trigram vs Pure AST)")
    lines.append("")
    lines.append(
        "| Repo | Symbol | DEFS | `ast+text` | `ast`-only | `text`-only (comments/strings/XAML) | "
        "Extra Recall vs Pure AST | Latency p50 / p95 |"
    )
    lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, data in repos.items():
        if not data.get("available"):
            continue
        sr = data["symbol_refs"]
        if not sr.get("available"):
            lines.append(f"| `{name}` | n/a ({sr.get('reason')}) | — | — | — | — | — | — |")
            continue
        extra = f"+{sr['extra_recall_over_pure_ast_pct']:.1f}%" if sr["extra_recall_over_pure_ast_pct"] is not None else "n/a"
        lines.append(
            f"| `{name}` | `{sr['symbol']}` | {sr['defs']} | {sr['ast_plus_text_refs']} | "
            f"{sr['ast_only_refs']} | **{sr['text_only_refs']}** | {extra} | {_fmt_ms(sr['latency'])} |"
        )
    lines.append("")

    # (f) git_focus
    lines.append("## 6. `git_focus` vs `git status + git diff + git log -n 5`")
    lines.append("")
    lines.append(
        "| Repo | `git_focus` p50 / p95 | Baseline `git` p50 / p95 | `git_focus` (`o200k`) | "
        "Baseline (`o200k`) | Token Savings | Unstaged Diff? |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for name, data in repos.items():
        if not data.get("available"):
            continue
        gf = data["git_focus"]
        if not gf.get("available"):
            lines.append(f"| `{name}` | n/a ({gf.get('reason')}) | — | — | — | — | — |")
            continue
        lines.append(
            f"| `{name}` | **{_fmt_ms(gf['git_focus']['latency'])}** | "
            f"{_fmt_ms(gf['baseline_git_status_diff_log5']['latency'])} | "
            f"{gf['git_focus']['tokens_text']['o200k_base']} | "
            f"{gf['baseline_git_status_diff_log5']['tokens']['o200k_base']} | "
            f"**{_fmt_pct(gf['savings_text_o200k_pct'])}** | "
            f"{'yes' if gf['working_tree_has_unstaged_diff'] else 'no (clean)'} |"
        )
    lines.append("")

    # (g) Cross-Agent Token Shield Layers
    lines.append("## 7. Cross-Agent Token Shield Layers")
    lines.append("")

    ts = shield["token_shield_static"]
    lines.append("### 7a. `TOKEN_SHIELD.md` Static KV-Cache Prefix")
    lines.append("")
    if ts.get("available"):
        lines.append("| Check | Measured Value |")
        lines.append("| --- | --- |")
        lines.append(f"| Lines (cap <= 45) | `{ts['line_count']}` (`within_budget={ts['within_45_line_budget']}`) |")
        lines.append(
            f"| Tokens (`o200k_base` / `cl100k_base` / bytes) | "
            f"**{ts['tokens']['o200k_base']}** / {ts['tokens']['cl100k_base']} / {ts['tokens']['bytes']} B |"
        )
        lines.append(f"| SHA-256 Stable Across Calls | `{ts['sha256_identical']}` (`{ts['sha256_call_1'][:16]}...`) |")
        lines.append(f"| Zero Dynamic Markers | `{ts['zero_dynamic_markers']}` |")
    else:
        lines.append(f"- Unavailable: `{ts.get('reason')}`")
    lines.append("")

    hk = shield["claude_hooks"]
    lines.append("### 7b. `claude_pretool_optimizer.py` Subprocess Hooks")
    lines.append("")
    if hk.get("available"):
        lines.append("| Hook Event | Behavior Verified | Latency p50 / p95 |")
        lines.append("| --- | --- | ---: |")
        ss = hk["session_start_already_optimized"]
        ps = hk["pretool_simple_command"]
        pc = hk["pretool_complex_piped_command"]
        lines.append(
            f"| `SessionStart` (optimized repo, `{ss['target_mode']}`) | "
            f"exit=0: `{ss['all_exit_zero']}` | {_fmt_ms(ss['latency'])} |"
        )
        lines.append(
            f"| `PreToolUse` (`{ps['input_command']}`) | "
            f"rewritten=`{ps['rewritten_command']}` (rtk_on_path=`{hk['rtk_installed_on_path']}`) | "
            f"{_fmt_ms(ps['latency'])} |"
        )
        lines.append(
            f"| `PreToolUse` (`{pc['input_command']}`) | "
            f"ignored_fail_open=`{pc['ignored_fail_open']}` | {_fmt_ms(pc['latency'])} |"
        )
    else:
        lines.append(f"- Unavailable: `{hk.get('reason')}`")
    lines.append("")

    rtk = shield["rtk_cli"]
    lines.append("### 7c. `rtk` CLI Compression & Empirical Fail-Open")
    lines.append("")
    if rtk.get("available"):
        lines.append("| Command | Raw (`o200k`) | `rtk` (`o200k`) | Token Savings | Raw p50 | `rtk` p50 |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
        for cmp_item in rtk["comparisons"]:
            lines.append(
                f"| `{cmp_item['rtk_command']}` vs `{cmp_item['raw_command']}` | "
                f"{cmp_item['raw_tokens']['o200k_base']} | {cmp_item['rtk_tokens']['o200k_base']} | "
                f"**{_fmt_pct(cmp_item['savings_o200k_pct'])}** | "
                f"{cmp_item['raw_latency']['p50_ms']:.2f} ms | {cmp_item['rtk_latency']['p50_ms']:.2f} ms |"
            )
        fo = rtk["fail_open_test"]
        lines.append("")
        if fo.get("available"):
            lines.append(
                f"- **Empirical fail-open check** (`{fo['command']}`): "
                f"`raw_rc={fo['raw_returncode']}`, `rtk_rc={fo['rtk_returncode']}`, "
                f"`exit_code_preserved={fo['exit_code_preserved']}`, "
                f"`error_output_preserved={fo['error_output_preserved']}`, "
                f"**`fail_open_passed={fo['fail_open_passed']}`**."
            )
        lines.append(
            f"- Windows collision safeguard: skipped `{', '.join(rtk['windows_collision_commands_skipped'])}`."
        )
    else:
        lines.append(f"- `rtk` CLI not installed (`{rtk.get('reason')}`); skipped cleanly.")
    lines.append("")

    ep = shield["ensure_project_optimized"]
    lines.append("### 7d. `ensure_project_optimized` Speed & Idempotency")
    lines.append("")
    lines.append("| Mode | Verification | Latency p50 / p95 |")
    lines.append("| --- | --- | ---: |")
    ca = ep["cold_apply_tempdir"]
    wc = ep["warm_check_apply_false"]
    lines.append(
        f"| Cold `apply=true` (TempDir) | preserved=`{ca['existing_rules_preserved']}`, "
        f"idempotent=`{ca['idempotent_second_call']}` | {_fmt_ms(ca['latency'])} |"
    )
    lines.append(
        f"| Warm `apply=false` (`{wc['target_repo']}`) | dry-run check | {_fmt_ms(wc['latency'])} |"
    )
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------
def parse_target_spec(raw: str) -> tuple[str, Path]:
    if "=" in raw:
        name, path_str = raw.split("=", 1)
        name = name.strip()
        path_str = path_str.strip()
    else:
        path_str = raw.strip()
        name = Path(path_str).name or "repo"
    if not name or not path_str:
        raise ValueError(f"Invalid --targets specification: {raw!r} (expected Name=Path)")
    return name, Path(path_str)


def parse_symbol_override(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise ValueError(f"Invalid --symbol specification: {raw!r} (expected RepoName=SymbolName)")
    repo_name, sym = raw.split("=", 1)
    return repo_name.strip(), sym.strip()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reproducible end-to-end benchmark harness for FastNavMCP"
    )
    parser.add_argument(
        "--preset",
        choices=["self"],
        default=None,
        help="Run autonomous benchmark on the local FastNavMCP repository clone",
    )
    parser.add_argument(
        "--targets",
        nargs="+",
        default=[],
        help="Target repositories formatted as Name=Path (e.g. FastNavMCP=. OtherRepo=../OtherRepo)",
    )
    parser.add_argument(
        "--symbol",
        action="append",
        default=[],
        help="Optional symbol_refs override per repo formatted as RepoName=SymbolName (repeatable)",
    )
    parser.add_argument(
        "--binary",
        default=None,
        help="Explicit path to fast-nav-mcp binary (auto-detected if omitted)",
    )
    parser.add_argument("--warmup", type=int, default=3, help="Warmup iterations (default: 3)")
    parser.add_argument("--runs", type=int, default=15, help="Measured warm iterations (default: 15)")
    parser.add_argument(
        "--cold-runs",
        type=int,
        default=None,
        help="Measured cold iterations for isolated cache builds (default: same as --runs)",
    )
    parser.add_argument(
        "--json-out",
        default=str(SCRIPT_DIR / "results.json"),
        help="Output path for JSON results (default: benchmarks/results.json)",
    )
    parser.add_argument(
        "--md-out",
        default=str(SCRIPT_DIR / "RESULTS.md"),
        help="Output path for Markdown summary (default: benchmarks/RESULTS.md)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    args = parse_args(argv)

    warmup = max(0, args.warmup)
    runs = max(1, args.runs)
    cold_runs = max(1, args.cold_runs if args.cold_runs is not None else runs)

    binary = detect_binary(args.binary)
    counter = TokenCounter()

    targets: list[tuple[str, Path]] = []
    if args.preset == "self" or not args.targets:
        targets.append(("FastNavMCP", REPO_ROOT))
    for spec in args.targets:
        name, path = parse_target_spec(spec)
        if not any(existing_name == name for existing_name, _ in targets):
            targets.append((name, path))

    symbol_overrides: dict[str, str] = {}
    for spec in args.symbol:
        r_name, sym = parse_symbol_override(spec)
        symbol_overrides[r_name] = sym

    print(f"[FastNavMCP Bench] binary={binary}")
    print(f"[FastNavMCP Bench] tokenizer_mode={counter.mode} warmup={warmup} runs={runs} cold_runs={cold_runs}")

    # (a) MCP Boot & Schema Footprint
    print("[1/4] Measuring MCP Boot & Schema Footprint...")
    boot_res = bench_mcp_boot_and_schema(binary, counter, warmup, runs)

    # (b..f) Per-Repo Benchmarks
    repos_res: dict[str, Any] = {}
    first_git_repo: Path | None = None
    first_valid_repo: Path | None = None

    print(f"[2/4] Running per-repository benchmarks ({len(targets)} target(s))...")
    for idx, (repo_name, repo_path) in enumerate(targets):
        if not repo_path.is_dir():
            print(f"  - {repo_name}: SKIPPED (path not found: {repo_path})")
            repos_res[repo_name] = {"available": False, "path": str(repo_path), "reason": "path_not_found"}
            continue

        resolved_repo = repo_path.resolve()
        if first_valid_repo is None:
            first_valid_repo = resolved_repo
        if (resolved_repo / ".git").exists():
            if first_git_repo is None:
                first_git_repo = resolved_repo
            else:
                # Prefer a git repo with unstaged changes so `rtk git status` measures real diff output
                st = run_cmd_timed(["git", "status", "--porcelain"], cwd=resolved_repo, timeout_s=5.0)
                if st.get("returncode") == 0 and st.get("stdout", "").strip():
                    first_git_repo = resolved_repo

        print(f"  - Benchmarking {repo_name} ({resolved_repo})...")
        warm_cache_dir = Path(tempfile.mkdtemp(prefix=f"fastnav_bench_warm_{idx}_"))
        try:
            warm_env = make_isolated_cache_env(warm_cache_dir)
            with McpClient(binary, env=warm_env) as warm_client:
                warm_client.initialize()

                repo_map_res, fixtures = bench_repo_map_cold_warm(
                    binary,
                    resolved_repo,
                    warm_client,
                    warm_cache_dir,
                    counter,
                    warmup,
                    runs,
                    cold_runs,
                )
                locate_res = bench_locate_and_baselines(
                    resolved_repo, warm_client, fixtures, counter, warmup, runs
                )
                slice_res = bench_read_slice(
                    resolved_repo, warm_client, fixtures, counter, warmup, runs
                )
                symrefs_res = bench_symbol_refs(
                    resolved_repo,
                    warm_client,
                    fixtures,
                    counter,
                    warmup,
                    runs,
                    override_symbol=symbol_overrides.get(repo_name),
                )
                git_res = bench_git_focus(
                    resolved_repo, warm_client, counter, warmup, runs
                )

            def _public_path(p: Path, label: str | None = None) -> str:
                try:
                    rel = p.resolve().relative_to(REPO_ROOT.resolve())
                    return "." if str(rel) == "." else rel.as_posix()
                except Exception:
                    return f"<local>/{label or p.name}"

            repos_res[repo_name] = {
                "available": True,
                "path": _public_path(resolved_repo, repo_name),
                "repo_map": repo_map_res,
                "locate_vs_baselines": locate_res,
                "read_slice": slice_res,
                "symbol_refs": symrefs_res,
                "git_focus": git_res,
            }
        finally:
            safe_rmtree(warm_cache_dir)

    # (g) Cross-Agent Token Shield Layers
    print("[3/4] Measuring Cross-Agent Token Shield Layers...")
    shield_cache = Path(tempfile.mkdtemp(prefix="fastnav_bench_shield_"))
    try:
        with McpClient(binary, env=make_isolated_cache_env(shield_cache)) as shield_client:
            shield_client.initialize()
            ensure_opt_res = bench_ensure_project_optimized(
                shield_client,
                first_valid_repo or REPO_ROOT,
                warmup,
                runs,
            )
    finally:
        safe_rmtree(shield_cache)

    shield_res = {
        "token_shield_static": bench_token_shield_static(counter),
        "claude_hooks": bench_claude_hooks(REPO_ROOT, warmup, runs),
        "rtk_cli": bench_rtk_cli(first_git_repo, first_valid_repo or REPO_ROOT, counter, warmup, runs),
        "ensure_project_optimized": ensure_opt_res,
    }

    report: dict[str, Any] = {
        "meta": {
            "timestamp_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "os": f"{platform.system()} {platform.release()}",
            "platform": sys.platform,
            "arch": platform.machine(),
            "cpu": detect_cpu_info(),
            "python_version": platform.python_version(),
            "binary_path": (
                binary.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
                if binary.resolve().is_relative_to(REPO_ROOT.resolve())
                else binary.name
            ),
            "tokenizer_mode": counter.mode,
            "warmup": warmup,
            "runs": runs,
            "cold_runs": cold_runs,
            "optional_cli_tools": {
                "rg": shutil.which("rg") is not None,
                "fd": (shutil.which("fd") or shutil.which("fdfind")) is not None,
                "rtk": (shutil.which("rtk") or shutil.which("rtk.exe")) is not None,
                "git": shutil.which("git") is not None,
                "tiktoken": counter.mode == "tiktoken",
            },
        },
        "mcp_boot_and_schema": boot_res,
        "repos": repos_res,
        "token_shield_layers": shield_res,
    }

    # Write JSON and Markdown outputs
    print("[4/4] Writing benchmark artifacts...")
    json_out = Path(args.json_out)
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    md_out = Path(args.md_out)
    md_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.write_text(render_markdown_report(report), encoding="utf-8")

    print(f"[Done] JSON -> {json_out}")
    print(f"[Done] MD   -> {md_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
