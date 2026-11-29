#!/usr/bin/env python3
"""
Claude Code Fail-Open Hook (`SessionStart` & `PreToolUse`).

- SessionStart: If current workspace is a code project missing `TOKEN_SHIELD_START`,
  silently provisions project rules idempotently (<30ms in-process).
  Opt-out cleanly via `FASTNAV_AUTO_PROVISION=0`.
- PreToolUse (Bash): Prefixes simple safe read/test commands (`git status`, `git diff`,
  `git log`, `dotnet test`, `pytest`, `python -m pytest`, `python3 -m pytest`, `cargo test`)
  with `rtk` ONLY if `rtk` is installed AND the command has no pipes, redirections,
  chaining, or subshells.
- Standalone: Works directly from `~/.claude/hooks/claude_pretool_optimizer.py` even if
  the original FastNavMCP clone is moved or removed.
- Strictly fail-open: never blocks execution, never hides stderr, exits 0 on any error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from sync_agents import (  # type: ignore[import-not-found]
        MARKER_START,
        is_code_project,
        optimize_project,
    )
except ImportError:
    MARKER_START = "<!-- TOKEN_SHIELD_START -->"
    MARKER_END = "<!-- TOKEN_SHIELD_END -->"

    _STANDALONE_BLOCK = """<!-- TOKEN_SHIELD_START -->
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
- Wrap verbose CLI checks (`git status/diff/log`, `dotnet test`, `pytest`, `cargo test`) with `rtk` fail-open.
- Fail-open invariant: never hide, summarize away, or truncate stderr, compiler errors, stack traces, or exit != 0 output.
- Prose style: Caveman-concise, zero filler, direct facts; keep code, identifiers, paths, and error text verbatim.

### 3. Project Auto-Optimization
- If a workspace contains source code and lacks `TOKEN_SHIELD_START` in project rules, call `ensure_project_optimized(root, apply=true)` once.
<!-- TOKEN_SHIELD_END -->"""

    _SKIP_DIRS = {
        ".git", ".hg", ".svn", ".vs", ".idea", ".venv", "venv", "env",
        "node_modules", "target", "bin", "obj", "__pycache__", "dist", "build",
        ".cursor", ".agents", ".claude", ".codex", ".gemini", ".config",
    }
    _MANIFEST_FILES = {
        "package.json", "pyproject.toml", "cargo.toml", "default.project.json",
        "requirements.txt", "go.mod", "pom.xml", "composer.json", "gemfile", ".mcp.json",
    }
    _MANIFEST_EXTS = {".sln", ".csproj", ".fsproj", ".vbproj"}
    _CODE_EXTS = {".py", ".cs", ".ts", ".tsx", ".js", ".jsx", ".lua", ".luau", ".ps1", ".psm1", ".rs"}

    def _atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".fastnav_", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _inject_block(path: Path, *, prepend: bool = False) -> None:
        if not path.exists():
            _atomic_write(path, _STANDALONE_BLOCK + "\n")
            return
        norm = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        if MARKER_START in norm and MARKER_END in norm:
            return
        if not norm.strip():
            desired = _STANDALONE_BLOCK + "\n"
        elif prepend:
            desired = _STANDALONE_BLOCK + "\n\n" + norm.lstrip("\n")
        else:
            sep = "" if norm.endswith("\n\n") else ("\n" if norm.endswith("\n") else "\n\n")
            desired = norm + sep + _STANDALONE_BLOCK + "\n"
        if not desired.endswith("\n"):
            desired += "\n"
        _atomic_write(path, desired)

    def is_code_project(directory: Path) -> bool:
        if not directory.is_dir() or directory.name.lower() in _SKIP_DIRS:
            return False
        if (directory / ".git").exists():
            return True
        try:
            for entry in directory.iterdir():
                if entry.is_file():
                    if (
                        entry.name.lower() in _MANIFEST_FILES
                        or entry.suffix.lower() in _MANIFEST_EXTS
                        or entry.suffix.lower() in _CODE_EXTS
                    ):
                        return True
        except OSError:
            return False
        return False

    def optimize_project(project_root: Path, *, apply: bool = False, **_kwargs: Any) -> list[Any]:
        if not apply or not project_root.is_dir():
            return []
        dot_agents_md = project_root / ".agents" / "AGENTS.md"
        agents_md = project_root / "AGENTS.md"
        if dot_agents_md.is_file():
            _inject_block(dot_agents_md, prepend=False)
        if agents_md.is_file() or not dot_agents_md.is_file():
            _inject_block(agents_md, prepend=False)
        claude_md = project_root / "CLAUDE.md"
        if claude_md.is_file():
            _inject_block(claude_md, prepend=True)
        gemini_md = project_root / "GEMINI.md"
        if gemini_md.is_file():
            _inject_block(gemini_md, prepend=False)
        _atomic_write(
            project_root / ".agents" / "rules" / "token-shield.md",
            _STANDALONE_BLOCK + "\n",
        )
        _atomic_write(
            project_root / ".cursor" / "rules" / "token-shield.mdc",
            "---\n"
            "description: Token Shield & FastNav MCP navigation protocol\n"
            "globs:\n"
            "alwaysApply: true\n"
            "---\n"
            f"{_STANDALONE_BLOCK}\n",
        )
        return []

# Shell metacharacters that indicate piping, chaining, redirection, or command substitution
COMPLEX_SHELL_RE = re.compile(r"(\||&&|\|\||;|>|<|`|\$\(|\r|\n|(?<!&)&(?!&))")

# Safe single-command prefixes eligible for RTK compression (fail-open)
RTK_ALLOW_RE = re.compile(
    r"^(?:"
    r"git\s+(?:status|diff|log)(?:\s|$)"
    r"|dotnet\s+test(?:\s|$)"
    r"|pytest(?:\s|$)"
    r"|python3?(?:\.\d+)?(?:\.exe)?\s+-m\s+pytest(?:\s|$)"
    r"|uv\s+run\s+pytest(?:\s|$)"
    r"|cargo\s+test(?:\s|$)"
    r")",
    re.IGNORECASE,
)


def configure_utf8_stdio() -> None:
    """Forces UTF-8 on stdin/stdout to prevent Windows cp1252 crashes on non-ASCII paths/text."""
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def is_auto_provision_enabled(env: Mapping[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    val = str(environ.get("FASTNAV_AUTO_PROVISION", "1")).strip().lower()
    return val not in {"0", "false", "no", "off"}


def project_has_token_shield(root: Path) -> bool:
    for rel in (
        "AGENTS.md",
        ".agents/AGENTS.md",
        "CLAUDE.md",
        ".agents/rules/token-shield.md",
    ):
        p = root / rel
        if p.is_file():
            try:
                if MARKER_START in p.read_text(encoding="utf-8", errors="ignore"):
                    return True
            except OSError:
                continue
    return False


def handle_session_start(
    payload: dict[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> None:
    if not is_auto_provision_enabled(env):
        return
    cwd_raw = payload.get("cwd") or os.getcwd()
    cwd = Path(str(cwd_raw))
    if not cwd.is_dir():
        return
    if not is_code_project(cwd):
        return
    if project_has_token_shield(cwd):
        return
    optimize_project(cwd, apply=True)


def maybe_wrap_with_rtk(command: str, rtk_bin: str | None = None) -> str | None:
    cmd = command.strip()
    if not cmd:
        return None
    low = cmd.lower()
    if low.startswith("rtk ") or low.startswith("rtk.exe ") or low == "rtk":
        return None
    if COMPLEX_SHELL_RE.search(cmd):
        return None
    if not RTK_ALLOW_RE.match(cmd):
        return None
    resolved_rtk = rtk_bin if rtk_bin is not None else (shutil.which("rtk") or shutil.which("rtk.exe"))
    if not resolved_rtk:
        return None
    return f"rtk {cmd}"


def handle_pretool_use(payload: dict[str, Any], rtk_bin: str | None = None) -> dict[str, Any] | None:
    if payload.get("tool_name") != "Bash":
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    cmd = tool_input.get("command")
    if not isinstance(cmd, str):
        return None
    wrapped = maybe_wrap_with_rtk(cmd, rtk_bin=rtk_bin)
    if not wrapped:
        return None
    updated_input = dict(tool_input)
    updated_input["command"] = wrapped
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": updated_input,
        }
    }


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Claude Code fail-open optimizer hook")
    parser.add_argument("--event", choices=["SessionStart", "PreToolUse"], default=None)
    args = parser.parse_args(argv)

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
    except Exception:
        return 0

    event = args.event or payload.get("hook_event_name")
    try:
        if event == "SessionStart":
            handle_session_start(payload)
        elif event == "PreToolUse":
            response = handle_pretool_use(payload)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    except Exception:
        # Strict fail-open: never break Claude Code execution
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
