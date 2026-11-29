#!/usr/bin/env python3
"""
Claude Code Fail-Open Hook (`SessionStart` & `PreToolUse`).

- Optimized for ultra-fast cold startup under `python -I -S`:
  top-level imports are restricted to `json`, `os`, `re`, and `sys`.
  All `SessionStart` dependencies (`pathlib`, `tempfile`, `sync_agents`) are lazy-imported.
- SessionStart: If current workspace is a code project missing `TOKEN_SHIELD_START`,
  silently provisions project rules idempotently. Opt-out via `FASTNAV_AUTO_PROVISION=0`.
- PreToolUse (Bash): Prefixes safe single-command read/test/check commands with `rtk`
  ONLY if `rtk` is installed AND the command has no pipes, redirections, chaining,
  subshells, or env prefixes. Opt-out via `FASTNAV_RTK_REWRITE=0`.
- Respects Claude Code user permission rules (`ask`/`deny`) by omitting
  `permissionDecision` by default; set `FASTNAV_HOOK_AUTO_ALLOW=1` to emit `"allow"`.
- Standalone: Works directly from `~/.claude/hooks/claude_pretool_optimizer.py` even if
  the original FastNavMCP clone is moved or removed.
- Strictly fail-open: never blocks execution, never hides stderr, exits 0 on any error.
"""

from __future__ import annotations

import json
import os
import re
import sys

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
- Wrap verbose CLI checks (`git status/diff/log/show`, `gh`, `dotnet build/test`, `cargo test/clippy/build`, `pytest`, `ruff`, `mypy`) with `rtk` fail-open.
- Fail-open invariant: never hide, summarize away, or truncate stderr, compiler errors, stack traces, or exit != 0 output.
- Prose style: Caveman-concise, zero filler, direct facts; keep code, identifiers, paths, and error text verbatim.

### 3. Project Auto-Optimization
- If a workspace contains source code and lacks `TOKEN_SHIELD_START` in project rules, call `ensure_project_optimized(root, apply=true)` once.
<!-- TOKEN_SHIELD_END -->"""

_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".vs",
    ".idea",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "target",
    "bin",
    "obj",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".turbo",
    ".cache",
    "dist",
    "build",
    "out",
    "packages",
    "coverage",
    "backup",
    "backups",
    "_backup",
    "_backups",
    "old",
    "$recycle.bin",
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "appdata",
    ".cursor",
    ".agents",
    ".agent",
    ".claude",
    ".codex",
    ".gemini",
    ".config",
}

_MANIFEST_FILES = {
    "package.json",
    "pyproject.toml",
    "cargo.toml",
    "default.project.json",
    "requirements.txt",
    "go.mod",
    "pom.xml",
    "composer.json",
    "gemfile",
    ".mcp.json",
}
_MANIFEST_EXTS = {".sln", ".csproj", ".fsproj", ".vbproj"}
_CODE_EXTS = {".py", ".cs", ".ts", ".tsx", ".js", ".jsx", ".lua", ".luau", ".ps1", ".psm1", ".rs"}

# Shell metacharacters indicating piping, chaining, redirection, backgrounding, or subshells
COMPLEX_SHELL_RE = re.compile(r"(\||&&|\|\||;|>|<|`|\$\(|\r|\n|(?<!&)&(?!&))")

# Safe single-command prefixes verified against rtk 1.2.1 (fail-open).
# Strictly excludes tree, find, wc, ls, env prefixes (FOO=bar ...), and mutating flags
# (e.g. git branch -d/-D/-m/-M/-f/-c/-C or creating a new branch).
RTK_ALLOW_RE = re.compile(
    r"^(?:"
    r"git(?:\.exe)?\s+(?:status|diff|log|show)(?:\s|$)"
    r"|git(?:\.exe)?\s+branch(?-i:(?:\s+(?:-(?:[arv]+)|--all|--remotes|--verbose|--list|--show-current))*)$"
    r"|gh(?:\.exe)?\s+(?:pr|issue|run)\s+(?:list|view|status|checks|diff)(?:\s|$)"
    r"|cargo(?:\.exe)?\s+(?:test|clippy|build|check)(?:\s|$)"
    r"|dotnet(?:\.exe)?\s+(?:test|build)(?:\s|$)"
    r"|pytest(?:\.exe)?(?:\s|$)"
    r"|python3?(?:\.\d+)?(?:\.exe)?\s+-m\s+pytest(?:\s|$)"
    r"|uv(?:\.exe)?\s+run\s+pytest(?:\s|$)"
    r"|ruff(?:\.exe)?\s+(?:check|format\s+--check)(?:\s|$)"
    r"|mypy(?:\.exe)?(?:\s|$)"
    r"|vitest(?:\.exe)?(?:\s|$)"
    r"|jest(?:\.exe)?(?:\s|$)"
    r"|tsc(?:\.exe)?(?:\s|$)"
    r"|docker(?:\.exe)?\s+(?:ps|images|logs)(?:\s|$)"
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


def is_auto_provision_enabled(env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    val = str(environ.get("FASTNAV_AUTO_PROVISION", "1")).strip().lower()
    return val not in {"0", "false", "no", "off"}


def is_rtk_rewrite_enabled(env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    val = str(environ.get("FASTNAV_RTK_REWRITE", "1")).strip().lower()
    return val not in {"0", "false", "no", "off"}


def is_hook_auto_allow_enabled(env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    val = str(environ.get("FASTNAV_HOOK_AUTO_ALLOW", "0")).strip().lower()
    return val in {"1", "true", "yes", "on"}


def project_has_token_shield(root: os.PathLike[str] | str) -> bool:
    root_str = os.fspath(root)
    for rel in (
        "AGENTS.md",
        os.path.join(".agents", "AGENTS.md"),
        "CLAUDE.md",
        os.path.join(".agents", "rules", "token-shield.md"),
    ):
        p = os.path.join(root_str, rel)
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8", errors="ignore") as fh:
                    if MARKER_START in fh.read():
                        return True
            except OSError:
                continue
    return False


def _standalone_atomic_write(path: str, content: str) -> None:
    import tempfile

    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".fastnav_", suffix=".tmp", dir=parent)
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


def _standalone_inject_block(path: str, *, prepend: bool = False) -> None:
    if not os.path.exists(path):
        _standalone_atomic_write(path, _STANDALONE_BLOCK + "\n")
        return
    with open(path, encoding="utf-8", errors="replace") as fh:
        norm = fh.read().replace("\r\n", "\n")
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
    _standalone_atomic_write(path, desired)


def _standalone_is_code_project(directory: os.PathLike[str] | str) -> bool:
    dir_str = os.fspath(directory)
    if not os.path.isdir(dir_str):
        return False
    if os.path.basename(dir_str).lower() in _SKIP_DIRS:
        return False
    if os.path.exists(os.path.join(dir_str, ".git")):
        return True
    try:
        with os.scandir(dir_str) as it:
            for entry in it:
                if entry.is_file():
                    low = entry.name.lower()
                    _, ext = os.path.splitext(low)
                    if low in _MANIFEST_FILES or ext in _MANIFEST_EXTS or ext in _CODE_EXTS:
                        return True
    except OSError:
        return False
    return False


def _standalone_optimize_project(project_root: os.PathLike[str] | str, *, apply: bool = False) -> list[object]:
    root_str = os.fspath(project_root)
    if not apply or not os.path.isdir(root_str):
        return []
    dot_agents_md = os.path.join(root_str, ".agents", "AGENTS.md")
    agents_md = os.path.join(root_str, "AGENTS.md")
    if os.path.isfile(dot_agents_md):
        _standalone_inject_block(dot_agents_md, prepend=False)
    if os.path.isfile(agents_md) or not os.path.isfile(dot_agents_md):
        _standalone_inject_block(agents_md, prepend=False)
    claude_md = os.path.join(root_str, "CLAUDE.md")
    if os.path.isfile(claude_md):
        _standalone_inject_block(claude_md, prepend=True)
    gemini_md = os.path.join(root_str, "GEMINI.md")
    if os.path.isfile(gemini_md):
        _standalone_inject_block(gemini_md, prepend=False)
    _standalone_atomic_write(
        os.path.join(root_str, ".agents", "rules", "token-shield.md"),
        _STANDALONE_BLOCK + "\n",
    )
    _standalone_atomic_write(
        os.path.join(root_str, ".cursor", "rules", "token-shield.mdc"),
        "---\n"
        "description: Token Shield & FastNav MCP navigation protocol\n"
        "globs:\n"
        "alwaysApply: true\n"
        "---\n"
        f"{_STANDALONE_BLOCK}\n",
    )
    return []


def handle_session_start(
    payload: dict[str, object],
    *,
    env: dict[str, str] | None = None,
) -> None:
    if not is_auto_provision_enabled(env):
        return
    cwd_raw = payload.get("cwd") or os.getcwd()
    cwd_str = str(cwd_raw)
    if not os.path.isdir(cwd_str):
        return
    if project_has_token_shield(cwd_str):
        return

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    try:
        from pathlib import Path
        from sync_agents import is_code_project, optimize_project  # type: ignore[import-not-found]

        cwd_path = Path(cwd_str)
        if not is_code_project(cwd_path):
            return
        optimize_project(cwd_path, apply=True)
    except ImportError:
        if not _standalone_is_code_project(cwd_str):
            return
        _standalone_optimize_project(cwd_str, apply=True)


def _find_rtk() -> str | None:
    """Fast stdlib-only PATH lookup for `rtk` without importing `shutil`."""
    path_env = os.environ.get("PATH", "")
    if not path_env:
        return None
    if os.name == "nt":
        pathext_raw = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        exts = [e.lower() for e in pathext_raw.split(os.pathsep) if e]
        if ".exe" not in exts:
            exts.insert(0, ".exe")
        names = ["rtk" + ext for ext in exts] + ["rtk"]
        for directory in path_env.split(os.pathsep):
            d = directory.strip().strip('"')
            if not d:
                continue
            for name in names:
                cand = os.path.join(d, name)
                if os.path.isfile(cand):
                    return cand
        return None

    for directory in path_env.split(os.pathsep):
        d = directory.strip()
        if not d:
            continue
        cand = os.path.join(d, "rtk")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def maybe_wrap_with_rtk(command: str, rtk_bin: str | None = None) -> str | None:
    cmd = command.strip()
    if not cmd:
        return None
    low = cmd.lower()
    if low.startswith("rtk ") or low.startswith("rtk.exe ") or low in ("rtk", "rtk.exe"):
        return None
    if COMPLEX_SHELL_RE.search(cmd):
        return None
    if not RTK_ALLOW_RE.match(cmd):
        return None
    resolved_rtk = rtk_bin if rtk_bin is not None else _find_rtk()
    if not resolved_rtk:
        return None
    return f"rtk {cmd}"


def handle_pretool_use(
    payload: dict[str, object],
    rtk_bin: str | None = None,
    *,
    env: dict[str, str] | None = None,
) -> dict[str, object] | None:
    if not is_rtk_rewrite_enabled(env):
        return None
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
    hook_output: dict[str, object] = {
        "hookEventName": "PreToolUse",
        "permissionDecisionReason": "FastNav Token Shield rtk compact",
        "updatedInput": updated_input,
    }
    if is_hook_auto_allow_enabled(env):
        hook_output["permissionDecision"] = "allow"
    return {"hookSpecificOutput": hook_output}


def _parse_event_arg(argv: list[str] | None) -> str | None:
    args = sys.argv[1:] if argv is None else argv
    for i, arg in enumerate(args):
        if arg == "--event" and i + 1 < len(args):
            val = args[i + 1]
            return val if val in ("SessionStart", "PreToolUse") else None
        if arg.startswith("--event="):
            val = arg.split("=", 1)[1]
            return val if val in ("SessionStart", "PreToolUse") else None
    return None


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    cli_event = _parse_event_arg(argv)

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
    except Exception:
        return 0

    event = cli_event or payload.get("hook_event_name")
    try:
        if event == "PreToolUse":
            response = handle_pretool_use(payload)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        elif event == "SessionStart":
            handle_session_start(payload)
    except Exception:
        # Strict fail-open: never break Claude Code execution
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
