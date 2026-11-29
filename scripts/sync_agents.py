#!/usr/bin/env python3
"""
FastNavMCP Cross-Agent & Multi-Project Synchronizer (Windows / macOS / Linux, Python 3.11+ stdlib only).

Features:
- Auto-detects `fast-nav-mcp` binary across Windows, macOS, and Linux (`target/release`, `~/.local/bin`, `PATH`).
- Registers `fast-nav` MCP server across Antigravity, Claude Code, Claude Desktop,
  OpenAI Codex (safe TOML), OpenCode (`mcp` schema), Cursor, Gemini CLI, Windsurf,
  Muse CLI (`$XDG_CONFIG_HOME/muse/settings.json` with `schema_version: 1`), and Cline.
- Respects `$XDG_CONFIG_HOME`, `$CODEX_HOME`, `$GEMINI_CLI_HOME`, and OS-native config paths.
- Supports `--only-installed` to avoid creating configs for agents not present on the machine.
- Injects/updates 100% static KV-cache-safe `TOKEN_SHIELD` rule blocks idempotently
  with automatic `.bak` backups and zero destruction of existing user rules.
- Syncs `skills/fast-nav/` to agent skill directories (including Muse CLI, Cline, and Gemini CLI).
- Installs a standalone copy of `claude_pretool_optimizer.py` into `~/.claude/hooks/`
  and registers fail-open `SessionStart` + `PreToolUse` hooks (`python -I -S`) in `~/.claude/settings.json`.
- Scans and optimizes multiple project roots idempotently.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MARKER_START = "<!-- TOKEN_SHIELD_START -->"
MARKER_END = "<!-- TOKEN_SHIELD_END -->"

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES_FILE = REPO_ROOT / "rules" / "TOKEN_SHIELD.md"
DEFAULT_SKILL_DIR = REPO_ROOT / "skills" / "fast-nav"
HOOK_SCRIPT = REPO_ROOT / "scripts" / "claude_pretool_optimizer.py"

FALLBACK_TOKEN_SHIELD_BLOCK = """<!-- TOKEN_SHIELD_START -->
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

SKIP_DIRS = {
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

PROJECT_MANIFEST_FILES = {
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

PROJECT_MANIFEST_EXTS = {".sln", ".csproj", ".fsproj", ".vbproj"}
CODE_EXTS = {".py", ".cs", ".ts", ".tsx", ".js", ".jsx", ".lua", ".luau", ".ps1", ".psm1", ".rs"}


@dataclass
class ActionResult:
    status: str  # ok, up_to_date, updated, created, would_update, would_create, skipped, warning, error
    target: str
    detail: str


def detect_default_binary(
    *,
    home: Path | None = None,
    is_windows: bool | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> Path:
    """Detects the platform-appropriate `fast-nav-mcp` binary path."""
    win = (os.name == "nt") if is_windows is None else is_windows
    exe_name = "fast-nav-mcp.exe" if win else "fast-nav-mcp"

    release_candidate = REPO_ROOT / "target" / "release" / exe_name
    if release_candidate.is_file():
        return release_candidate

    user_home = home or Path.home()
    local_bin_candidate = user_home / ".local" / "bin" / exe_name
    if local_bin_candidate.is_file():
        return local_bin_candidate

    on_path = which_fn(exe_name) or which_fn("fast-nav-mcp")
    if on_path:
        return Path(on_path)

    return release_candidate


DEFAULT_BINARY = detect_default_binary()


def resolve_agent_paths(
    *,
    home: Path,
    appdata: Path | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Path]:
    """Resolves cross-OS configuration paths respecting XDG, CODEX_HOME, and GEMINI_CLI_HOME."""
    plat = platform or sys.platform
    environ = env if env is not None else os.environ

    xdg_raw = (environ.get("XDG_CONFIG_HOME") or "").strip()
    xdg_config = Path(xdg_raw) if xdg_raw else (home / ".config")

    codex_raw = (environ.get("CODEX_HOME") or "").strip()
    codex_home = Path(codex_raw) if codex_raw else (home / ".codex")

    gemini_raw = (environ.get("GEMINI_CLI_HOME") or "").strip()
    gemini_home = Path(gemini_raw) if gemini_raw else (home / ".gemini")

    if plat.startswith("win"):
        if appdata is not None:
            editor_config_root = appdata
        else:
            appdata_raw = (environ.get("APPDATA") or "").strip()
            editor_config_root = Path(appdata_raw) if appdata_raw else (home / "AppData" / "Roaming")
    elif plat == "darwin":
        editor_config_root = home / "Library" / "Application Support"
    else:
        editor_config_root = xdg_config

    localappdata_raw = (environ.get("LOCALAPPDATA") or "").strip()
    if localappdata_raw:
        muse_win_cmd = Path(localappdata_raw) / "Programs" / "muse" / "muse.cmd"
    else:
        muse_win_cmd = home / "AppData" / "Local" / "Programs" / "muse" / "muse.cmd"

    claude_desktop_dir = editor_config_root / "Claude"
    opencode_dir = xdg_config / "opencode"
    muse_dir = xdg_config / "muse"
    claude_dir = home / ".claude"
    windsurf_dir = home / ".codeium" / "windsurf"

    cline_dir = home / ".cline"
    cline_data_dir = cline_dir / "data"
    cline_docs_dir = home / "Documents" / "Cline"
    cline_antigravity_dir = (
        editor_config_root / "Antigravity" / "User" / "globalStorage" / "saoudrizwan.claude-dev"
    )
    cline_vscode_dir = (
        editor_config_root / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev"
    )
    cline_cursor_dir = (
        editor_config_root / "Cursor" / "User" / "globalStorage" / "saoudrizwan.claude-dev"
    )

    return {
        "xdg_config": xdg_config,
        "codex_home": codex_home,
        "gemini_home": gemini_home,
        "claude_desktop_dir": claude_desktop_dir,
        "claude_desktop_config": claude_desktop_dir / "claude_desktop_config.json",
        "opencode_dir": opencode_dir,
        "opencode_config": opencode_dir / "opencode.json",
        "opencode_agents": opencode_dir / "AGENTS.md",
        "opencode_skills": opencode_dir / "skills" / "fast-nav",
        "muse_dir": muse_dir,
        "muse_settings": muse_dir / "settings.json",
        "muse_rules": muse_dir / "AGENTS.md",
        "muse_skill": muse_dir / "skills" / "fast-nav",
        "muse_win_cmd": muse_win_cmd,
        "cline_dir": cline_dir,
        "cline_data_dir": cline_data_dir,
        "cline_cli_mcp": cline_data_dir / "settings" / "cline_mcp_settings.json",
        "cline_docs_dir": cline_docs_dir,
        "cline_rules": cline_docs_dir / "Rules" / "token-shield.md",
        "cline_skills": cline_dir / "skills" / "fast-nav",
        "cline_antigravity_dir": cline_antigravity_dir,
        "cline_antigravity_mcp": cline_antigravity_dir / "settings" / "cline_mcp_settings.json",
        "cline_vscode_dir": cline_vscode_dir,
        "cline_vscode_mcp": cline_vscode_dir / "settings" / "cline_mcp_settings.json",
        "cline_cursor_dir": cline_cursor_dir,
        "cline_cursor_mcp": cline_cursor_dir / "settings" / "cline_mcp_settings.json",
        "claude_dir": claude_dir,
        "claude_json": home / ".claude.json",
        "claude_md": claude_dir / "CLAUDE.md",
        "claude_settings": claude_dir / "settings.json",
        "claude_skills": claude_dir / "skills" / "fast-nav",
        "claude_hook_dest": claude_dir / "hooks" / "claude_pretool_optimizer.py",
        "codex_config": codex_home / "config.toml",
        "codex_agents": codex_home / "AGENTS.md",
        "codex_skills": codex_home / "skills" / "fast-nav",
        "antigravity_config": gemini_home / "antigravity" / "mcp_config.json",
        "gemini_mcp_config": gemini_home / "config" / "mcp_config.json",
        "gemini_settings": gemini_home / "settings.json",
        "gemini_rule": gemini_home / "config" / "rules" / "token-shield.md",
        "gemini_md": gemini_home / "GEMINI.md",
        "gemini_skills": gemini_home / "config" / "skills" / "fast-nav",
        "gemini_cli_skill": gemini_home / "skills" / "fast-nav",
        "cursor_dir": home / ".cursor",
        "cursor_mcp": home / ".cursor" / "mcp.json",
        "windsurf_dir": windsurf_dir,
        "windsurf_mcp": windsurf_dir / "mcp_config.json",
        "windsurf_rules": windsurf_dir / "memories" / "global_rules.md",
        "agents_dir": home / ".agents",
        "agents_skills": home / ".agents" / "skills" / "fast-nav",
    }


def detect_installed_agents(
    paths: dict[str, Path],
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> dict[str, bool]:
    """Detects which agent families are already present on the machine."""
    gemini_home = paths["gemini_home"]
    return {
        "antigravity": (gemini_home / "antigravity").exists() or (gemini_home / "config").exists(),
        "gemini_cli": gemini_home.exists() or which_fn("gemini") is not None,
        "claude_code": paths["claude_dir"].exists()
        or paths["claude_json"].exists()
        or which_fn("claude") is not None,
        "claude_desktop": paths["claude_desktop_dir"].exists(),
        "codex": paths["codex_home"].exists() or which_fn("codex") is not None,
        "opencode": paths["opencode_dir"].exists() or which_fn("opencode") is not None,
        "muse": paths["muse_dir"].is_dir()
        or which_fn("muse") is not None
        or paths["muse_win_cmd"].is_file(),
        "cline": paths["cline_dir"].is_dir()
        or paths["cline_docs_dir"].is_dir()
        or paths["cline_antigravity_dir"].is_dir()
        or paths["cline_vscode_dir"].is_dir()
        or paths["cline_cursor_dir"].is_dir(),
        "cursor": paths["cursor_dir"].exists() or which_fn("cursor") is not None,
        "windsurf": paths["windsurf_dir"].exists()
        or paths["windsurf_dir"].parent.exists()
        or which_fn("windsurf") is not None,
        "agents_shared": paths["agents_dir"].exists(),
    }


def detect_cline_mcp_targets(paths: dict[str, Path]) -> list[Path]:
    """Returns all detected Cline MCP config files, defaulting to CLI path if none detected yet."""
    targets: list[Path] = []
    if paths["cline_data_dir"].is_dir() or paths["cline_cli_mcp"].is_file():
        targets.append(paths["cline_cli_mcp"])
    for dir_key, mcp_key in (
        ("cline_antigravity_dir", "cline_antigravity_mcp"),
        ("cline_vscode_dir", "cline_vscode_mcp"),
        ("cline_cursor_dir", "cline_cursor_mcp"),
    ):
        if paths[dir_key].is_dir() or paths[mcp_key].is_file():
            targets.append(paths[mcp_key])
    if not targets:
        targets.append(paths["cline_cli_mcp"])
    return targets


def load_canonical_block() -> str:
    if DEFAULT_RULES_FILE.is_file():
        text = DEFAULT_RULES_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
        if MARKER_START in text and MARKER_END in text:
            return text
    return FALLBACK_TOKEN_SHIELD_BLOCK


def build_cursor_mdc(block: str) -> str:
    return (
        "---\n"
        "description: Token Shield & FastNav MCP navigation protocol\n"
        "globs:\n"
        "alwaysApply: true\n"
        "---\n"
        f"{block}\n"
    )


def backup_file(path: Path) -> None:
    if path.exists() and path.is_file():
        bak = path.with_name(path.name + ".bak")
        shutil.copy2(path, bak)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup_file(path)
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


def sync_marked_markdown(
    path: Path,
    block: str,
    *,
    mode: str = "append",  # "append" | "prepend" | "dedicated"
    apply: bool = False,
) -> ActionResult:
    if mode == "dedicated":
        desired = block.rstrip("\n") + "\n"
        if path.exists():
            current = path.read_text(encoding="utf-8").replace("\r\n", "\n")
            if current == desired:
                return ActionResult("up_to_date", str(path), "exact_match")
            if not apply:
                return ActionResult("would_update", str(path), "dedicated_rule")
            atomic_write_text(path, desired)
            return ActionResult("updated", str(path), "dedicated_rule")
        if not apply:
            return ActionResult("would_create", str(path), "dedicated_rule")
        atomic_write_text(path, desired)
        return ActionResult("created", str(path), "dedicated_rule")

    if not path.exists():
        desired = block.rstrip("\n") + "\n"
        if not apply:
            return ActionResult("would_create", str(path), "new_file_with_markers")
        atomic_write_text(path, desired)
        return ActionResult("created", str(path), "new_file_with_markers")

    raw = path.read_text(encoding="utf-8")
    norm = raw.replace("\r\n", "\n")
    s_idx = norm.find(MARKER_START)
    e_idx = norm.find(MARKER_END)

    if s_idx != -1 and e_idx != -1 and s_idx < e_idx:
        end_full = e_idx + len(MARKER_END)
        current_block = norm[s_idx:end_full]
        if current_block == block:
            return ActionResult("up_to_date", str(path), "markers_current")
        updated = norm[:s_idx] + block + norm[end_full:]
        if not updated.endswith("\n"):
            updated += "\n"
        if not apply:
            return ActionResult("would_update", str(path), "replace_marked_block")
        atomic_write_text(path, updated)
        return ActionResult("updated", str(path), "replace_marked_block")

    # Markers absent: preserve 100% of existing user content
    if norm.strip() == "":
        desired = block + "\n"
    elif mode == "prepend":
        desired = block + "\n\n" + norm.lstrip("\n")
        if not desired.endswith("\n"):
            desired += "\n"
    else:
        sep = "" if norm.endswith("\n\n") else ("\n" if norm.endswith("\n") else "\n\n")
        desired = norm + sep + block + "\n"

    if not apply:
        return ActionResult("would_update", str(path), f"{mode}_marked_block")
    atomic_write_text(path, desired)
    return ActionResult("updated", str(path), f"{mode}_marked_block")


def sync_standard_mcp_json(path: Path, binary_path: str, *, apply: bool) -> ActionResult:
    """Syncs `mcpServers["fast-nav"]` in standard MCP JSON configs without clobbering existing keys."""
    desired_entry = {"command": binary_path, "args": []}

    if path.exists():
        raw = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return ActionResult("error", str(path), f"invalid_json_untouched: {exc.msg}")
        if not isinstance(data, dict):
            return ActionResult("error", str(path), "root_not_json_object")
    else:
        data = {}

    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        return ActionResult("error", str(path), "mcpServers_not_object")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers

    existing = servers.get("fast-nav")
    if isinstance(existing, dict) and existing.get("command") == binary_path and existing.get("args", []) == []:
        return ActionResult("up_to_date", str(path), "mcpServers.fast-nav")

    # Preserve any extra user fields (e.g. env, disabled) if entry already existed
    if isinstance(existing, dict):
        merged = dict(existing)
        merged["command"] = binary_path
        merged["args"] = []
        servers["fast-nav"] = merged
    else:
        servers["fast-nav"] = desired_entry

    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    json.loads(serialized)

    action = "would_update" if path.exists() else "would_create"
    if not apply:
        return ActionResult(action, str(path), "mcpServers.fast-nav")
    existed = path.exists()
    atomic_write_text(path, serialized)
    return ActionResult("updated" if existed else "created", str(path), "mcpServers.fast-nav")


def sync_muse_settings_json(path: Path, binary_path: str, *, apply: bool) -> ActionResult:
    """
    Syncs Muse CLI (`$XDG_CONFIG_HOME/muse/settings.json`):
    - Preserves all existing user keys.
    - Guarantees `"schema_version": 1` (required at Muse startup).
    - Sets `mcpServers["fast-nav"] = {"command": binary_path, "args": []}`.
    """
    if path.exists():
        raw = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return ActionResult("error", str(path), f"invalid_json_untouched: {exc.msg}")
        if not isinstance(data, dict):
            return ActionResult("error", str(path), "root_not_json_object")
    else:
        data = {"schema_version": 1}

    schema_val = data.get("schema_version")
    schema_ok = isinstance(schema_val, int) and not isinstance(schema_val, bool) and schema_val >= 1

    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        return ActionResult("error", str(path), "mcpServers_not_object")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers

    existing = servers.get("fast-nav")
    mcp_ok = (
        isinstance(existing, dict)
        and existing.get("command") == binary_path
        and existing.get("args") == []
    )

    if schema_ok and mcp_ok:
        return ActionResult("up_to_date", str(path), "muse.mcpServers.fast-nav")

    if not schema_ok:
        data["schema_version"] = 1

    if isinstance(existing, dict):
        merged = dict(existing)
        merged["command"] = binary_path
        merged["args"] = []
        servers["fast-nav"] = merged
    else:
        servers["fast-nav"] = {"command": binary_path, "args": []}

    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    json.loads(serialized)

    action = "would_update" if path.exists() else "would_create"
    if not apply:
        return ActionResult(action, str(path), "muse.mcpServers.fast-nav")
    existed = path.exists()
    atomic_write_text(path, serialized)
    return ActionResult("updated" if existed else "created", str(path), "muse.mcpServers.fast-nav")


def sync_cline_mcp_json(path: Path, binary_path: str, *, apply: bool) -> ActionResult:
    """
    Syncs Cline `cline_mcp_settings.json`:
    - Sets `mcpServers["fast-nav"]` with `command`, `args`, `disabled`, and `autoApprove`.
    - Preserves existing `autoApprove` entries and any extra user fields.
    """
    if path.exists():
        raw = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return ActionResult("error", str(path), f"invalid_json_untouched: {exc.msg}")
        if not isinstance(data, dict):
            return ActionResult("error", str(path), "root_not_json_object")
    else:
        data = {}

    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        return ActionResult("error", str(path), "mcpServers_not_object")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers

    existing = servers.get("fast-nav")
    mcp_ok = (
        isinstance(existing, dict)
        and existing.get("command") == binary_path
        and existing.get("args") == []
        and isinstance(existing.get("disabled"), bool)
        and isinstance(existing.get("autoApprove"), list)
    )
    if mcp_ok:
        return ActionResult("up_to_date", str(path), "cline.mcpServers.fast-nav")

    if isinstance(existing, dict):
        merged = dict(existing)
        merged["command"] = binary_path
        merged["args"] = []
        if not isinstance(merged.get("disabled"), bool):
            merged["disabled"] = False
        if not isinstance(merged.get("autoApprove"), list):
            merged["autoApprove"] = []
        servers["fast-nav"] = merged
    else:
        servers["fast-nav"] = {
            "command": binary_path,
            "args": [],
            "disabled": False,
            "autoApprove": [],
        }

    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    json.loads(serialized)

    action = "would_update" if path.exists() else "would_create"
    if not apply:
        return ActionResult(action, str(path), "cline.mcpServers.fast-nav")
    existed = path.exists()
    atomic_write_text(path, serialized)
    return ActionResult("updated" if existed else "created", str(path), "cline.mcpServers.fast-nav")


def sync_opencode_json(path: Path, binary_path: str, *, apply: bool) -> ActionResult:
    """
    Syncs OpenCode config respecting its native `"mcp"` schema:
      {"mcp": {"fast-nav": {"type": "local", "command": [binary_path], "enabled": true}}}
    Never invents `"mcpServers"` and respects user-selected `"enabled": false`.
    """
    if path.exists():
        raw = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return ActionResult("error", str(path), f"invalid_json_untouched: {exc.msg}")
        if not isinstance(data, dict):
            return ActionResult("error", str(path), "root_not_json_object")
    else:
        data = {}

    mcp_section = data.get("mcp")
    if mcp_section is not None and not isinstance(mcp_section, dict):
        return ActionResult("error", str(path), "mcp_section_not_object")
    if mcp_section is None:
        mcp_section = {}
        data["mcp"] = mcp_section

    desired_cmd = [binary_path]
    existing = mcp_section.get("fast-nav")
    mcp_ok = (
        isinstance(existing, dict)
        and existing.get("type") == "local"
        and existing.get("command") == desired_cmd
        and isinstance(existing.get("enabled"), bool)
    )
    skill_perm_ok = True
    perm = data.get("permission")
    if isinstance(perm, dict) and isinstance(perm.get("skill"), dict):
        skill_map = perm["skill"]
        if skill_map.get("fast-nav") != "allow":
            skill_perm_ok = False
            skill_map["fast-nav"] = "allow"

    if mcp_ok and skill_perm_ok:
        return ActionResult("up_to_date", str(path), "mcp.fast-nav")

    if isinstance(existing, dict):
        merged = dict(existing)
        merged["type"] = "local"
        merged["command"] = desired_cmd
        if not isinstance(merged.get("enabled"), bool):
            merged["enabled"] = True
        mcp_section["fast-nav"] = merged
    else:
        mcp_section["fast-nav"] = {
            "type": "local",
            "command": desired_cmd,
            "enabled": True,
        }

    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    json.loads(serialized)

    action = "would_update" if path.exists() else "would_create"
    if not apply:
        return ActionResult(action, str(path), "mcp.fast-nav")
    existed = path.exists()
    atomic_write_text(path, serialized)
    return ActionResult("updated" if existed else "created", str(path), "mcp.fast-nav")


def sync_codex_toml(path: Path, binary_path: str, *, apply: bool) -> ActionResult:
    """
    Safely adds/updates `[mcp_servers.fast-nav]` in `$CODEX_HOME/config.toml`
    preserving all existing comments, formatting, and sections.
    Validates with `tomllib.loads` before writing.
    """
    existing_text = ""
    parsed: dict[str, Any] = {}
    if path.exists():
        existing_text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        if existing_text.strip():
            try:
                parsed = tomllib.loads(existing_text)
            except tomllib.TOMLDecodeError as exc:
                return ActionResult("error", str(path), f"invalid_toml_untouched: {exc}")

    existing_entry = parsed.get("mcp_servers", {}).get("fast-nav")
    if isinstance(existing_entry, dict) and existing_entry.get("command") == binary_path and existing_entry.get("args", []) == []:
        return ActionResult("up_to_date", str(path), "mcp_servers.fast-nav")

    escaped_cmd = json.dumps(binary_path)
    block_lines = [
        "[mcp_servers.fast-nav]",
        f"command = {escaped_cmd}",
        "args = []",
    ]
    new_block = "\n".join(block_lines) + "\n"

    header_re = re.compile(
        r'^[ \t]*\[mcp_servers\.(?:fast-nav|"fast-nav"|\'fast-nav\')\][ \t]*(?:#.*)?$'
    )
    any_header_re = re.compile(r"^[ \t]*\[")

    lines = existing_text.splitlines()
    start_idx = next((i for i, ln in enumerate(lines) if header_re.match(ln)), None)

    if start_idx is not None:
        end_idx = len(lines)
        for j in range(start_idx + 1, len(lines)):
            if any_header_re.match(lines[j]):
                end_idx = j
                break
        replacement = list(block_lines)
        if end_idx < len(lines):
            replacement.append("")
        new_lines = lines[:start_idx] + replacement + lines[end_idx:]
        new_text = "\n".join(new_lines).rstrip("\n") + "\n"
    else:
        if existing_text.strip() == "":
            new_text = new_block
        else:
            sep = "\n" if existing_text.endswith("\n\n") else ("\n" if existing_text.endswith("\n") else "\n\n")
            new_text = existing_text + sep + new_block

    try:
        validated = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        return ActionResult("error", str(path), f"generated_toml_invalid: {exc}")

    if validated.get("mcp_servers", {}).get("fast-nav", {}).get("command") != binary_path:
        return ActionResult("error", str(path), "toml_postcheck_mismatch")

    action = "would_update" if path.exists() else "would_create"
    if not apply:
        return ActionResult(action, str(path), "mcp_servers.fast-nav")
    existed = path.exists()
    atomic_write_text(path, new_text)
    return ActionResult("updated" if existed else "created", str(path), "mcp_servers.fast-nav")


def sync_hook_file(src_hook: Path, dst_hook: Path, *, apply: bool) -> ActionResult:
    """Copies `claude_pretool_optimizer.py` into `~/.claude/hooks/` so the hook stays standalone."""
    if not src_hook.is_file():
        return ActionResult("error", str(dst_hook), f"source_hook_missing: {src_hook}")

    src_text = src_hook.read_text(encoding="utf-8").replace("\r\n", "\n")
    if dst_hook.is_file():
        dst_text = dst_hook.read_text(encoding="utf-8").replace("\r\n", "\n")
        if dst_text == src_text:
            return ActionResult("up_to_date", str(dst_hook), "standalone_hook")
        if not apply:
            return ActionResult("would_update", str(dst_hook), "standalone_hook")
        atomic_write_text(dst_hook, src_text)
        _ensure_executable_bit(dst_hook)
        return ActionResult("updated", str(dst_hook), "standalone_hook")

    if not apply:
        return ActionResult("would_create", str(dst_hook), "standalone_hook")
    atomic_write_text(dst_hook, src_text)
    _ensure_executable_bit(dst_hook)
    return ActionResult("created", str(dst_hook), "standalone_hook")


def _ensure_executable_bit(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass


def sync_claude_hooks(settings_path: Path, hook_script: Path, *, apply: bool) -> ActionResult:
    """Registers fail-open `SessionStart` and `PreToolUse` (Bash) hooks (`-I -S`) in `~/.claude/settings.json`."""
    if settings_path.exists():
        raw = settings_path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return ActionResult("error", str(settings_path), f"invalid_json_untouched: {exc.msg}")
        if not isinstance(data, dict):
            return ActionResult("error", str(settings_path), "root_not_json_object")
    else:
        data = {}

    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        return ActionResult("error", str(settings_path), "hooks_not_object")
    if hooks is None:
        hooks = {}
        data["hooks"] = hooks

    script_str = str(hook_script)
    py_exe = sys.executable
    session_cmd = f'"{py_exe}" -I -S "{script_str}" --event SessionStart'
    pretool_cmd = f'"{py_exe}" -I -S "{script_str}" --event PreToolUse'

    changed = False
    changed |= _ensure_claude_hook_event(hooks, "SessionStart", None, session_cmd)
    changed |= _ensure_claude_hook_event(hooks, "PreToolUse", "Bash", pretool_cmd)

    if not changed and settings_path.exists():
        return ActionResult("up_to_date", str(settings_path), "claude_hooks_present")

    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    json.loads(serialized)

    action = "would_update" if settings_path.exists() else "would_create"
    if not apply:
        return ActionResult(action, str(settings_path), "SessionStart+PreToolUse")
    existed = settings_path.exists()
    atomic_write_text(settings_path, serialized)
    return ActionResult("updated" if existed else "created", str(settings_path), "SessionStart+PreToolUse")


def _ensure_claude_hook_event(
    hooks: dict[str, Any],
    event_name: str,
    matcher: str | None,
    command: str,
) -> bool:
    entries = hooks.get(event_name)
    if not isinstance(entries, list):
        entries = []
        hooks[event_name] = entries

    marker = "claude_pretool_optimizer.py"
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        subhooks = entry.get("hooks")
        if not isinstance(subhooks, list):
            continue
        for h in subhooks:
            if isinstance(h, dict) and marker in str(h.get("command", "")):
                if (
                    h.get("type") == "command"
                    and h.get("command") == command
                    and (matcher is None or entry.get("matcher") == matcher)
                ):
                    return False
                h["type"] = "command"
                h["command"] = command
                if matcher is not None:
                    entry["matcher"] = matcher
                return True

    new_entry: dict[str, Any] = {
        "hooks": [{"type": "command", "command": command}],
    }
    if matcher is not None:
        new_entry["matcher"] = matcher
    entries.append(new_entry)
    return True


def sync_skill_dir(src_skill_dir: Path, dst_skill_dir: Path, *, apply: bool) -> ActionResult:
    if not src_skill_dir.is_dir():
        return ActionResult("error", str(dst_skill_dir), f"source_skill_missing: {src_skill_dir}")

    src_files = sorted(p for p in src_skill_dir.rglob("*") if p.is_file())
    needs_update = False
    for sf in src_files:
        rel = sf.relative_to(src_skill_dir)
        df = dst_skill_dir / rel
        if not df.exists() or df.read_bytes() != sf.read_bytes():
            needs_update = True
            break

    if not needs_update:
        return ActionResult("up_to_date", str(dst_skill_dir), f"files={len(src_files)}")

    if not apply:
        action = "would_update" if dst_skill_dir.exists() else "would_create"
        return ActionResult(action, str(dst_skill_dir), f"sync_files={len(src_files)}")

    existed = dst_skill_dir.exists()
    for sf in src_files:
        rel = sf.relative_to(src_skill_dir)
        df = dst_skill_dir / rel
        df.parent.mkdir(parents=True, exist_ok=True)
        if not df.exists() or df.read_bytes() != sf.read_bytes():
            shutil.copy2(sf, df)
    return ActionResult("updated" if existed else "created", str(dst_skill_dir), f"files={len(src_files)}")


def is_code_project(directory: Path) -> bool:
    """Returns True if directory looks like a real software project."""
    if not directory.is_dir():
        return False
    if directory.name.lower() in SKIP_DIRS:
        return False
    if (directory / ".git").exists():
        return True
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        low = entry.name.lower()
        if entry.is_file():
            if low in PROJECT_MANIFEST_FILES:
                return True
            if entry.suffix.lower() in PROJECT_MANIFEST_EXTS:
                return True
            if entry.suffix.lower() in CODE_EXTS:
                return True
    return False


def has_strong_project_marker(directory: Path) -> bool:
    if (directory / ".git").exists():
        return True
    try:
        for entry in directory.iterdir():
            if entry.is_file():
                low = entry.name.lower()
                if low in PROJECT_MANIFEST_FILES or entry.suffix.lower() in PROJECT_MANIFEST_EXTS:
                    return True
    except OSError:
        return False
    return False


def discover_projects(scan_roots: list[Path], max_depth: int = 2) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()

    def add_project(p: Path) -> None:
        resolved = p.resolve()
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            found.append(resolved)

    def is_ignored_dir(p: Path, depth: int) -> bool:
        low = p.name.lower()
        if low in SKIP_DIRS or "_backup" in low or low.endswith("_old"):
            return True
        if depth >= 2 and not (p / ".git").exists() and low in {"src", "scripts", "modules"}:
            return True
        return False

    def walk(cur: Path, depth: int) -> None:
        if not cur.is_dir():
            return
        if depth > 0 and is_ignored_dir(cur, depth):
            return
        strong = has_strong_project_marker(cur)
        if strong:
            add_project(cur)
            if depth < max_depth:
                try:
                    for child in sorted(cur.iterdir()):
                        if child.is_dir() and not is_ignored_dir(child, depth + 1):
                            if (child / ".git").exists():
                                walk(child, depth + 1)
                except OSError:
                    pass
            return

        if depth > 0 and is_code_project(cur):
            add_project(cur)
            return

        if depth >= max_depth:
            return
        try:
            children = sorted(cur.iterdir())
        except OSError:
            return
        before = len(found)
        for child in children:
            if child.is_dir() and not is_ignored_dir(child, depth + 1):
                walk(child, depth + 1)
        child_found_any = len(found) > before
        if depth == 0 and not child_found_any and is_code_project(cur):
            add_project(cur)

    for root in scan_roots:
        if root.exists() and root.is_dir():
            walk(root, 0)
    return found


def optimize_project(
    project_root: Path,
    *,
    binary_path: str | None = None,
    block: str | None = None,
    apply: bool = False,
) -> list[ActionResult]:
    results: list[ActionResult] = []
    if not project_root.is_dir():
        return [ActionResult("error", str(project_root), "not_a_directory")]

    resolved_bin = binary_path or str(detect_default_binary())
    rule_block = block or load_canonical_block()

    agents_md = project_root / "AGENTS.md"
    dot_agents_md = project_root / ".agents" / "AGENTS.md"

    if dot_agents_md.is_file():
        results.append(sync_marked_markdown(dot_agents_md, rule_block, mode="append", apply=apply))
    if agents_md.is_file() or not dot_agents_md.is_file():
        results.append(sync_marked_markdown(agents_md, rule_block, mode="append", apply=apply))

    claude_md = project_root / "CLAUDE.md"
    if claude_md.is_file():
        results.append(sync_marked_markdown(claude_md, rule_block, mode="prepend", apply=apply))

    gemini_md = project_root / "GEMINI.md"
    if gemini_md.is_file():
        results.append(sync_marked_markdown(gemini_md, rule_block, mode="append", apply=apply))

    agents_rule = project_root / ".agents" / "rules" / "token-shield.md"
    results.append(sync_marked_markdown(agents_rule, rule_block, mode="dedicated", apply=apply))

    cursor_mdc = project_root / ".cursor" / "rules" / "token-shield.mdc"
    mdc_content = build_cursor_mdc(rule_block)
    if cursor_mdc.exists():
        cur_txt = cursor_mdc.read_text(encoding="utf-8").replace("\r\n", "\n")
        if cur_txt == mdc_content:
            results.append(ActionResult("up_to_date", str(cursor_mdc), "cursor_mdc"))
        elif not apply:
            results.append(ActionResult("would_update", str(cursor_mdc), "cursor_mdc"))
        else:
            atomic_write_text(cursor_mdc, mdc_content)
            results.append(ActionResult("updated", str(cursor_mdc), "cursor_mdc"))
    else:
        if not apply:
            results.append(ActionResult("would_create", str(cursor_mdc), "cursor_mdc"))
        else:
            atomic_write_text(cursor_mdc, mdc_content)
            results.append(ActionResult("created", str(cursor_mdc), "cursor_mdc"))

    mcp_json = project_root / ".mcp.json"
    if mcp_json.is_file():
        results.append(sync_standard_mcp_json(mcp_json, resolved_bin, apply=apply))

    return results


def sync_all_agents(
    *,
    home: Path,
    appdata: Path | None = None,
    binary_path: str,
    skill_dir: Path = DEFAULT_SKILL_DIR,
    hook_script: Path = HOOK_SCRIPT,
    apply: bool = False,
    only_installed: bool = False,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> list[ActionResult]:
    results: list[ActionResult] = []
    block = load_canonical_block()
    paths = resolve_agent_paths(home=home, appdata=appdata, platform=platform, env=env)
    installed = detect_installed_agents(paths, which_fn=which_fn)

    def enabled(family: str, target: Path) -> bool:
        if not only_installed or installed.get(family, False):
            return True
        results.append(ActionResult("skipped", str(target), f"not_installed:{family}"))
        return False

    # 1. MCP Server Registrations across supported agent clients
    standard_mcp_targets: list[tuple[str, Path]] = [
        ("antigravity", paths["gemini_mcp_config"]),
        ("antigravity", paths["antigravity_config"]),
        ("claude_code", paths["claude_json"]),
        ("claude_desktop", paths["claude_desktop_config"]),
        ("cursor", paths["cursor_mcp"]),
        ("gemini_cli", paths["gemini_settings"]),
        ("windsurf", paths["windsurf_mcp"]),
    ]
    for family, target in standard_mcp_targets:
        if enabled(family, target):
            results.append(sync_standard_mcp_json(target, binary_path, apply=apply))

    if enabled("codex", paths["codex_config"]):
        results.append(sync_codex_toml(paths["codex_config"], binary_path, apply=apply))
    if enabled("opencode", paths["opencode_config"]):
        results.append(sync_opencode_json(paths["opencode_config"], binary_path, apply=apply))
    if enabled("muse", paths["muse_settings"]):
        results.append(sync_muse_settings_json(paths["muse_settings"], binary_path, apply=apply))

    for cline_mcp in detect_cline_mcp_targets(paths):
        if enabled("cline", cline_mcp):
            results.append(sync_cline_mcp_json(cline_mcp, binary_path, apply=apply))

    # 2. Global Rules (100% static KV-cache prefix)
    rule_targets: list[tuple[str, Path, str]] = [
        ("antigravity", paths["gemini_rule"], "dedicated"),
        ("claude_code", paths["claude_md"], "prepend"),
        ("codex", paths["codex_agents"], "append"),
        ("opencode", paths["opencode_agents"], "append"),
        ("muse", paths["muse_rules"], "append"),
        ("cline", paths["cline_rules"], "dedicated"),
        ("gemini_cli", paths["gemini_md"], "append"),
        ("windsurf", paths["windsurf_rules"], "append"),
    ]
    for family, target, mode in rule_targets:
        if enabled(family, target):
            results.append(sync_marked_markdown(target, block, mode=mode, apply=apply))

    # 3. Skill Sync (8 agent skill directories)
    skill_targets: list[tuple[str, Path]] = [
        ("antigravity", paths["gemini_skills"]),
        ("gemini_cli", paths["gemini_cli_skill"]),
        ("agents_shared", paths["agents_skills"]),
        ("claude_code", paths["claude_skills"]),
        ("codex", paths["codex_skills"]),
        ("opencode", paths["opencode_skills"]),
        ("muse", paths["muse_skill"]),
        ("cline", paths["cline_skills"]),
    ]
    for family, dst in skill_targets:
        if enabled(family, dst):
            results.append(sync_skill_dir(skill_dir, dst, apply=apply))

    # 4. Standalone Claude Code hook copy + `~/.claude/settings.json` registration
    if enabled("claude_code", paths["claude_hook_dest"]):
        results.append(sync_hook_file(hook_script, paths["claude_hook_dest"], apply=apply))
        results.append(
            sync_claude_hooks(paths["claude_settings"], paths["claude_hook_dest"], apply=apply)
        )

    return results


def verify_all(
    *,
    home: Path,
    appdata: Path | None = None,
    binary_path: str,
    projects: list[Path],
    skill_dir: Path = DEFAULT_SKILL_DIR,
    hook_script: Path = HOOK_SCRIPT,
    only_installed: bool = False,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> tuple[bool, list[ActionResult]]:
    """Runs dry-run verification + syntax checks. Returns (all_clean, results)."""
    res = sync_all_agents(
        home=home,
        appdata=appdata,
        binary_path=binary_path,
        skill_dir=skill_dir,
        hook_script=hook_script,
        apply=False,
        only_installed=only_installed,
        platform=platform,
        env=env,
        which_fn=which_fn,
    )
    for proj in projects:
        res.extend(optimize_project(proj, binary_path=binary_path, apply=False))

    if not Path(binary_path).is_file():
        res.append(ActionResult("warning", binary_path, "binary_not_built_yet"))

    all_clean = all(r.status in {"up_to_date", "ok", "warning", "skipped"} for r in res)
    return all_clean, res


def print_results(results: list[ActionResult]) -> None:
    print("STATUS\tTARGET\tDETAIL")
    for r in results:
        print(f"{r.status}\t{r.target}\t{r.detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotent cross-agent & multi-project synchronizer for FastNavMCP"
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    mode_group.add_argument("--apply", action="store_true", help="Apply all changes with .bak backups")
    mode_group.add_argument("--verify", action="store_true", help="Verify all configs/rules/skills are synced")

    parser.add_argument(
        "--binary",
        default=str(detect_default_binary()),
        help="Path to fast-nav-mcp binary (auto-detected by OS if omitted)",
    )
    parser.add_argument(
        "--only-installed",
        action="store_true",
        help="Only configure agents whose directories or binaries already exist on this machine",
    )
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="Optimize specific project directory (repeatable)",
    )
    parser.add_argument(
        "--scan-roots",
        nargs="+",
        default=[],
        help="Scan root directories and optimize all detected code projects",
    )
    parser.add_argument(
        "--projects-only",
        action="store_true",
        help="Only run project optimization (skip global agent sync)",
    )
    parser.add_argument("--home", default=str(Path.home()), help="Override user HOME directory")
    parser.add_argument(
        "--appdata",
        default=None,
        help="Override Windows APPDATA directory (ignored on macOS/Linux)",
    )

    args = parser.parse_args(argv)
    home = Path(args.home)
    appdata = Path(args.appdata) if args.appdata else None

    projects: list[Path] = [Path(p) for p in args.project]
    if args.scan_roots:
        projects.extend(discover_projects([Path(r) for r in args.scan_roots]))

    unique_projects: list[Path] = []
    seen_p: set[str] = set()
    for p in projects:
        k = os.path.normcase(str(p.resolve() if p.exists() else p))
        if k not in seen_p:
            seen_p.add(k)
            unique_projects.append(p)

    if args.verify:
        all_clean, results = verify_all(
            home=home,
            appdata=appdata,
            binary_path=args.binary,
            projects=unique_projects,
            only_installed=args.only_installed,
        )
        print_results(results)
        return 0 if all_clean else 1

    apply_flag = bool(args.apply)
    results: list[ActionResult] = []
    if not args.projects_only:
        results.extend(
            sync_all_agents(
                home=home,
                appdata=appdata,
                binary_path=args.binary,
                apply=apply_flag,
                only_installed=args.only_installed,
            )
        )
    for proj in unique_projects:
        results.extend(optimize_project(proj, binary_path=args.binary, apply=apply_flag))

    print_results(results)
    has_errors = any(r.status == "error" for r in results)
    return 1 if has_errors else 0


if __name__ == "__main__":
    sys.exit(main())
