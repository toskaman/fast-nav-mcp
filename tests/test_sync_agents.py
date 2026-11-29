#!/usr/bin/env python3
"""Unit tests for FastNavMCP cross-agent sync and Claude Code fail-open hooks."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import claude_pretool_optimizer as hook  # noqa: E402
import sync_agents as sa  # noqa: E402


class TestFastNavSyncAndHooks(unittest.TestCase):
    def test_canonical_static_block_constraints(self) -> None:
        block = sa.load_canonical_block()
        lines = block.splitlines()
        self.assertLessEqual(len(lines), 45, f"Block too long: {len(lines)} lines")
        self.assertEqual(lines[0], sa.MARKER_START)
        self.assertEqual(lines[-1], sa.MARKER_END)
        for token in (
            "git_focus",
            "repo_map",
            "locate",
            "read_slice",
            "symbol_refs",
            "ensure_project_optimized",
            "rtk",
        ):
            self.assertIn(token, block)
        for forbidden in ("2026-", "2025-", "C:\\Users", "E:\\"):
            self.assertNotIn(forbidden, block)
        self.assertEqual(sa.FALLBACK_TOKEN_SHIELD_BLOCK, block)
        self.assertEqual(hook._STANDALONE_BLOCK, block)

    def test_skill_progressive_disclosure_limits(self) -> None:
        skill_md = ROOT_DIR / "skills" / "fast-nav" / "SKILL.md"
        ref_md = ROOT_DIR / "skills" / "fast-nav" / "references" / "BENCHMARKS_2026.md"
        self.assertTrue(skill_md.is_file())
        self.assertTrue(ref_md.is_file())
        lines = skill_md.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 80)
        self.assertEqual(lines[0], "---")

    def test_cross_agent_sync_preserves_existing_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            appdata = base / "appdata"
            fake_bin = str(base / "fast-nav-mcp.exe")

            claude_md = home / ".claude" / "CLAUDE.md"
            claude_md.parent.mkdir(parents=True, exist_ok=True)
            claude_md.write_text("# Existing Claude Rules\n@rtk-instructions.md\n", encoding="utf-8")

            opencode_agents = home / ".config" / "opencode" / "AGENTS.md"
            opencode_agents.parent.mkdir(parents=True, exist_ok=True)
            opencode_agents.write_text(
                "# OPENCODE_V2_TOOL_ROUTING\n- Keep custom tool routing intact.\n",
                encoding="utf-8",
            )

            opencode_json = home / ".config" / "opencode" / "opencode.json"
            opencode_json.write_text(
                json.dumps(
                    {
                        "$schema": "https://opencode.ai/config.json",
                        "mcp": {
                            "existing-srv": {"type": "local", "command": ["echo", "hi"]}
                        },
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            codex_toml = home / ".codex" / "config.toml"
            codex_toml.parent.mkdir(parents=True, exist_ok=True)
            codex_toml.write_text(
                '# User Codex config\nmodel = "gpt-5"\n\n[mcp_servers.other]\ncommand = "other-mcp"\nargs = ["--flag"]\n',
                encoding="utf-8",
            )

            claude_settings = home / ".claude" / "settings.json"
            claude_settings.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "hooks": {
                            "PreToolUse": [
                                {"matcher": "Write", "hooks": [{"type": "command", "command": "echo keep"}]}
                            ]
                        },
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            # 1. Dry-run must NOT modify existing files
            dry_res = sa.sync_all_agents(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                apply=False,
                platform="win32",
                env={},
            )
            self.assertTrue(any(r.status.startswith("would_") for r in dry_res))
            self.assertEqual(
                claude_md.read_text(encoding="utf-8"),
                "# Existing Claude Rules\n@rtk-instructions.md\n",
            )

            # 2. First apply
            res1 = sa.sync_all_agents(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                apply=True,
                platform="win32",
                env={},
            )
            self.assertFalse(any(r.status == "error" for r in res1), f"Errors: {res1}")

            # Verify backup `.bak` created for modified pre-existing files
            self.assertTrue((home / ".claude" / "CLAUDE.md.bak").is_file())
            self.assertTrue((home / ".codex" / "config.toml.bak").is_file())
            self.assertTrue((home / ".config" / "opencode" / "opencode.json.bak").is_file())

            # Verify standalone hook copied into ~/.claude/hooks/ and registered with -I -S in settings.json
            installed_hook = home / ".claude" / "hooks" / "claude_pretool_optimizer.py"
            self.assertTrue(installed_hook.is_file())
            settings_data = json.loads(claude_settings.read_text(encoding="utf-8"))
            self.assertEqual(settings_data["theme"], "dark")
            self.assertEqual(len(settings_data["hooks"]["PreToolUse"]), 2)
            self.assertEqual(len(settings_data["hooks"]["SessionStart"]), 1)
            session_cmd = settings_data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
            pretool_cmd = settings_data["hooks"]["PreToolUse"][1]["hooks"][0]["command"]
            self.assertIn(str(installed_hook), session_cmd)
            self.assertIn(" -I -S ", session_cmd)
            self.assertIn(" -I -S ", pretool_cmd)

            # Verify CLAUDE.md prepended markers AND preserved rtk-instructions
            claude_after = claude_md.read_text(encoding="utf-8")
            self.assertTrue(claude_after.startswith(sa.MARKER_START))
            self.assertIn("@rtk-instructions.md", claude_after)

            # Verify OpenCode AGENTS.md preserved custom rules
            oc_agents_after = opencode_agents.read_text(encoding="utf-8")
            self.assertIn("OPENCODE_V2_TOOL_ROUTING", oc_agents_after)
            self.assertIn(sa.MARKER_START, oc_agents_after)

            # Verify OpenCode JSON uses "mcp" schema (NEVER "mcpServers") & preserves existing-srv
            oc_data = json.loads(opencode_json.read_text(encoding="utf-8"))
            self.assertNotIn("mcpServers", oc_data)
            self.assertIn("existing-srv", oc_data["mcp"])
            self.assertEqual(oc_data["mcp"]["fast-nav"]["type"], "local")
            self.assertEqual(oc_data["mcp"]["fast-nav"]["command"], [fake_bin])

            # Verify Codex TOML parses cleanly and preserves existing server & comment
            codex_raw = codex_toml.read_text(encoding="utf-8")
            self.assertIn("# User Codex config", codex_raw)
            codex_parsed = tomllib.loads(codex_raw)
            self.assertEqual(codex_parsed["model"], "gpt-5")
            self.assertEqual(codex_parsed["mcp_servers"]["other"]["command"], "other-mcp")
            self.assertEqual(codex_parsed["mcp_servers"]["fast-nav"]["command"], fake_bin)

            # Verify Muse CLI settings use ~/.config/muse (NEVER APPDATA) with schema_version: 1
            muse_settings = home / ".config" / "muse" / "settings.json"
            self.assertTrue(muse_settings.is_file())
            self.assertFalse((appdata / "muse").exists())
            muse_data = json.loads(muse_settings.read_text(encoding="utf-8"))
            self.assertEqual(muse_data["schema_version"], 1)
            self.assertEqual(muse_data["mcpServers"]["fast-nav"], {"command": fake_bin, "args": []})

            # Verify Cline default MCP, rules, and skill
            cline_mcp = home / ".cline" / "data" / "settings" / "cline_mcp_settings.json"
            cline_data = json.loads(cline_mcp.read_text(encoding="utf-8"))
            self.assertEqual(
                cline_data["mcpServers"]["fast-nav"],
                {"command": fake_bin, "args": [], "disabled": False, "autoApprove": []},
            )
            self.assertTrue((home / "Documents" / "Cline" / "Rules" / "token-shield.md").is_file())

            # Verify all standard JSON configs parse cleanly
            for rel in (
                home / ".gemini" / "config" / "mcp_config.json",
                home / ".gemini" / "antigravity" / "mcp_config.json",
                home / ".claude.json",
                appdata / "Claude" / "claude_desktop_config.json",
                home / ".cursor" / "mcp.json",
                home / ".gemini" / "settings.json",
                home / ".codeium" / "windsurf" / "mcp_config.json",
            ):
                parsed = json.loads(rel.read_text(encoding="utf-8"))
                self.assertEqual(parsed["mcpServers"]["fast-nav"]["command"], fake_bin)

            # Verify skills copied to all 8 directories
            for skill_dst in (
                home / ".gemini" / "config" / "skills" / "fast-nav",
                home / ".gemini" / "skills" / "fast-nav",
                home / ".agents" / "skills" / "fast-nav",
                home / ".claude" / "skills" / "fast-nav",
                home / ".codex" / "skills" / "fast-nav",
                home / ".config" / "opencode" / "skills" / "fast-nav",
                home / ".config" / "muse" / "skills" / "fast-nav",
                home / ".cline" / "skills" / "fast-nav",
            ):
                self.assertTrue((skill_dst / "SKILL.md").is_file(), f"Missing SKILL.md in {skill_dst}")
                self.assertTrue((skill_dst / "references" / "BENCHMARKS_2026.md").is_file())

            # Snapshot bytes before 2nd run
            snap_claude = claude_md.read_bytes()
            snap_codex = codex_toml.read_bytes()
            snap_oc_json = opencode_json.read_bytes()
            snap_oc_md = opencode_agents.read_bytes()
            snap_muse = muse_settings.read_bytes()
            snap_cline = cline_mcp.read_bytes()

            # 3. Second apply -> 100% idempotent byte-for-byte
            res2 = sa.sync_all_agents(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                apply=True,
                platform="win32",
                env={},
            )
            self.assertTrue(
                all(r.status == "up_to_date" for r in res2),
                f"Expected all up_to_date on 2nd run, got: {[r for r in res2 if r.status != 'up_to_date']}",
            )
            self.assertEqual(claude_md.read_bytes(), snap_claude)
            self.assertEqual(codex_toml.read_bytes(), snap_codex)
            self.assertEqual(opencode_json.read_bytes(), snap_oc_json)
            self.assertEqual(opencode_agents.read_bytes(), snap_oc_md)
            self.assertEqual(muse_settings.read_bytes(), snap_muse)
            self.assertEqual(cline_mcp.read_bytes(), snap_cline)

            # 4. --verify returns clean
            clean, _ = sa.verify_all(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                projects=[],
                platform="win32",
                env={},
            )
            self.assertTrue(clean)

    def test_macos_linux_paths_env_overrides_and_only_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            custom_xdg = base / "xdg_cfg"
            custom_codex = base / "custom_codex"
            custom_gemini = base / "custom_gemini"

            # macOS Claude Desktop path
            mac_paths = sa.resolve_agent_paths(home=home, platform="darwin", env={})
            self.assertEqual(
                mac_paths["claude_desktop_config"],
                home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
            )

            # Linux XDG + CODEX_HOME + GEMINI_CLI_HOME overrides
            linux_env = {
                "XDG_CONFIG_HOME": str(custom_xdg),
                "CODEX_HOME": str(custom_codex),
                "GEMINI_CLI_HOME": str(custom_gemini),
            }
            linux_paths = sa.resolve_agent_paths(home=home, platform="linux", env=linux_env)
            self.assertEqual(
                linux_paths["claude_desktop_config"],
                custom_xdg / "Claude" / "claude_desktop_config.json",
            )
            self.assertEqual(linux_paths["opencode_config"], custom_xdg / "opencode" / "opencode.json")
            self.assertEqual(linux_paths["muse_settings"], custom_xdg / "muse" / "settings.json")
            self.assertEqual(linux_paths["codex_config"], custom_codex / "config.toml")
            self.assertEqual(linux_paths["gemini_settings"], custom_gemini / "settings.json")
            self.assertEqual(linux_paths["gemini_cli_skill"], custom_gemini / "skills" / "fast-nav")

            # Seed ONLY Claude Code and Codex as installed
            (home / ".claude").mkdir(parents=True)
            custom_codex.mkdir(parents=True)
            fake_bin = str(base / "fast-nav-mcp")

            res = sa.sync_all_agents(
                home=home,
                binary_path=fake_bin,
                apply=True,
                only_installed=True,
                platform="linux",
                env=linux_env,
                which_fn=lambda _: None,
            )
            self.assertFalse(any(r.status == "error" for r in res))
            self.assertTrue((home / ".claude.json").is_file())
            self.assertTrue((home / ".claude" / "hooks" / "claude_pretool_optimizer.py").is_file())
            self.assertTrue((custom_codex / "config.toml").is_file())

            # Uninstalled agents must NOT have configs created
            self.assertFalse((home / ".cursor" / "mcp.json").exists())
            self.assertFalse((custom_xdg / "opencode" / "opencode.json").exists())
            self.assertFalse((custom_xdg / "muse" / "settings.json").exists())
            self.assertFalse((custom_xdg / "Claude" / "claude_desktop_config.json").exists())
            self.assertFalse((custom_gemini / "settings.json").exists())
            self.assertFalse((custom_gemini / "skills" / "fast-nav").exists())
            self.assertFalse((home / ".codeium" / "windsurf" / "mcp_config.json").exists())
            self.assertFalse((home / ".cline").exists())
            self.assertFalse((home / "Documents" / "Cline").exists())

            # Verify with --only-installed passes cleanly
            clean, _ = sa.verify_all(
                home=home,
                binary_path=fake_bin,
                projects=[],
                only_installed=True,
                platform="linux",
                env=linux_env,
                which_fn=lambda _: None,
            )
            self.assertTrue(clean)

    def test_muse_cli_sync_schema_version_and_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            appdata = base / "appdata"
            localappdata = base / "localappdata"
            fake_bin = str(base / "fast-nav-mcp.exe")

            # Detection via LOCALAPPDATA\Programs\muse\muse.cmd even before ~/.config/muse exists
            muse_cmd = localappdata / "Programs" / "muse" / "muse.cmd"
            muse_cmd.parent.mkdir(parents=True, exist_ok=True)
            muse_cmd.write_text("@echo off\n", encoding="utf-8")

            env = {"LOCALAPPDATA": str(localappdata)}
            paths = sa.resolve_agent_paths(home=home, appdata=appdata, platform="win32", env=env)
            self.assertEqual(paths["muse_settings"], home / ".config" / "muse" / "settings.json")
            self.assertEqual(paths["muse_rules"], home / ".config" / "muse" / "AGENTS.md")
            self.assertEqual(paths["muse_skill"], home / ".config" / "muse" / "skills" / "fast-nav")

            detected = sa.detect_installed_agents(paths, which_fn=lambda _: None)
            self.assertTrue(detected["muse"])

            # Pre-seed Muse settings.json WITHOUT schema_version + existing keys & AGENTS.md
            paths["muse_dir"].mkdir(parents=True, exist_ok=True)
            paths["muse_settings"].write_text(
                json.dumps(
                    {
                        "theme": "midnight",
                        "mcpServers": {"other": {"command": "other.exe", "args": []}},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            paths["muse_rules"].write_text("# Custom Muse Rules\n- Keep concise.\n", encoding="utf-8")

            res = sa.sync_all_agents(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                apply=True,
                only_installed=True,
                platform="win32",
                env=env,
                which_fn=lambda _: None,
            )
            self.assertFalse(any(r.status == "error" for r in res))

            # Verify Muse settings preserved user keys, enforced schema_version=1, and added fast-nav
            muse_json = json.loads(paths["muse_settings"].read_text(encoding="utf-8"))
            self.assertEqual(muse_json["schema_version"], 1)
            self.assertEqual(muse_json["theme"], "midnight")
            self.assertIn("other", muse_json["mcpServers"])
            self.assertEqual(muse_json["mcpServers"]["fast-nav"], {"command": fake_bin, "args": []})

            # Verify AGENTS.md appended markers and preserved existing rules
            muse_md = paths["muse_rules"].read_text(encoding="utf-8")
            self.assertIn("# Custom Muse Rules", muse_md)
            self.assertIn(sa.MARKER_START, muse_md)

            # Verify skill synced and APPDATA\muse never created
            self.assertTrue((paths["muse_skill"] / "SKILL.md").is_file())
            self.assertFalse((appdata / "muse").exists())

            # Verify idempotency + --verify clean
            clean, verify_res = sa.verify_all(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                projects=[],
                only_installed=True,
                platform="win32",
                env=env,
                which_fn=lambda _: None,
            )
            self.assertTrue(clean, f"Expected clean verify, got: {verify_res}")

    def test_cline_multi_location_sync_preserves_auto_approve_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            appdata = base / "appdata"
            fake_bin = str(base / "fast-nav-mcp.exe")

            # Seed Antigravity + VS Code Cline extension storages + CLI Cline settings
            ag_mcp = appdata / "Antigravity" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"
            vs_mcp = appdata / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"
            cli_mcp = home / ".cline" / "data" / "settings" / "cline_mcp_settings.json"

            ag_mcp.parent.mkdir(parents=True, exist_ok=True)
            vs_mcp.parent.mkdir(parents=True, exist_ok=True)
            cli_mcp.parent.mkdir(parents=True, exist_ok=True)

            ag_mcp.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "fast-nav": {
                                "command": "old-fast-nav.exe",
                                "args": [],
                                "autoApprove": ["locate", "read_slice"],
                            },
                            "other": {"command": "other.exe", "args": []},
                        }
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            vs_mcp.write_text(json.dumps({"mcpServers": {}}, indent=2) + "\n", encoding="utf-8")
            cli_mcp.write_text(json.dumps({"mcpServers": {}}, indent=2) + "\n", encoding="utf-8")

            res = sa.sync_all_agents(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                apply=True,
                only_installed=True,
                platform="win32",
                env={},
                which_fn=lambda _: None,
            )
            self.assertFalse(any(r.status == "error" for r in res))

            # Antigravity preserved autoApprove and other server
            ag_data = json.loads(ag_mcp.read_text(encoding="utf-8"))
            self.assertIn("other", ag_data["mcpServers"])
            self.assertEqual(
                ag_data["mcpServers"]["fast-nav"],
                {
                    "command": fake_bin,
                    "args": [],
                    "disabled": False,
                    "autoApprove": ["locate", "read_slice"],
                },
            )
            # VS Code and CLI received full Cline MCP entry
            for cfg in (vs_mcp, cli_mcp):
                parsed = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual(
                    parsed["mcpServers"]["fast-nav"],
                    {"command": fake_bin, "args": [], "disabled": False, "autoApprove": []},
                )

            # Rules and skill created
            cline_rules = home / "Documents" / "Cline" / "Rules" / "token-shield.md"
            self.assertTrue(cline_rules.is_file())
            self.assertIn(sa.MARKER_START, cline_rules.read_text(encoding="utf-8"))
            self.assertTrue((home / ".cline" / "skills" / "fast-nav" / "SKILL.md").is_file())

            # Second run + verify clean
            clean, verify_res = sa.verify_all(
                home=home,
                appdata=appdata,
                binary_path=fake_bin,
                projects=[],
                only_installed=True,
                platform="win32",
                env={},
                which_fn=lambda _: None,
            )
            self.assertTrue(clean, f"Drift detected: {verify_res}")

        # Verify editor-only Cline installation stays idempotent after ~/.cline/skills creation
        with tempfile.TemporaryDirectory() as tmp2:
            base2 = Path(tmp2)
            home2 = base2 / "home"
            appdata2 = base2 / "appdata"
            fake_bin2 = str(base2 / "fast-nav-mcp.exe")
            ag_dir = appdata2 / "Antigravity" / "User" / "globalStorage" / "saoudrizwan.claude-dev"
            ag_dir.mkdir(parents=True, exist_ok=True)

            sa.sync_all_agents(
                home=home2,
                appdata=appdata2,
                binary_path=fake_bin2,
                apply=True,
                only_installed=True,
                platform="win32",
                env={},
                which_fn=lambda _: None,
            )
            self.assertTrue((ag_dir / "settings" / "cline_mcp_settings.json").is_file())
            self.assertTrue((home2 / ".cline" / "skills" / "fast-nav" / "SKILL.md").is_file())
            self.assertFalse((home2 / ".cline" / "data" / "settings" / "cline_mcp_settings.json").exists())

            clean2, verify_res2 = sa.verify_all(
                home=home2,
                appdata=appdata2,
                binary_path=fake_bin2,
                projects=[],
                only_installed=True,
                platform="win32",
                env={},
                which_fn=lambda _: None,
            )
            self.assertTrue(clean2, f"Expected clean verify on editor-only Cline, got: {verify_res2}")

    def test_opencode_enabled_false_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            oc_json = base / "opencode.json"
            fake_bin = str(base / "fast-nav-mcp.exe")

            initial_payload = (
                json.dumps(
                    {
                        "mcp": {
                            "fast-nav": {
                                "type": "local",
                                "command": [fake_bin],
                                "enabled": False,
                            }
                        }
                    },
                    indent=2,
                )
                + "\n"
            )
            oc_json.write_text(initial_payload, encoding="utf-8")
            snap = oc_json.read_bytes()

            res_apply = sa.sync_opencode_json(oc_json, fake_bin, apply=True)
            self.assertEqual(res_apply.status, "up_to_date")
            self.assertEqual(oc_json.read_bytes(), snap)
            self.assertFalse(oc_json.with_name(oc_json.name + ".bak").exists())

            res_dry = sa.sync_opencode_json(oc_json, fake_bin, apply=False)
            self.assertEqual(res_dry.status, "up_to_date")

            # Updating binary path while enabled=False preserves enabled=False and becomes idempotent
            new_bin = str(base / "v2" / "fast-nav-mcp.exe")
            res_upd = sa.sync_opencode_json(oc_json, new_bin, apply=True)
            self.assertEqual(res_upd.status, "updated")
            updated_data = json.loads(oc_json.read_text(encoding="utf-8"))
            self.assertIs(updated_data["mcp"]["fast-nav"]["enabled"], False)
            self.assertEqual(updated_data["mcp"]["fast-nav"]["command"], [new_bin])
            self.assertEqual(sa.sync_opencode_json(oc_json, new_bin, apply=False).status, "up_to_date")

    def test_claude_hooks_upgrade_adds_isolated_no_site_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            settings_path = base / "settings.json"
            hook_script = base / "claude_pretool_optimizer.py"
            py_exe = sys.executable

            # Seed legacy hook entries WITHOUT -I -S plus an unrelated user hook
            legacy_settings = {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f'"{py_exe}" "{hook_script}" --event SessionStart',
                                }
                            ]
                        }
                    ],
                    "PreToolUse": [
                        {
                            "matcher": "Write",
                            "hooks": [{"type": "command", "command": "echo keep"}],
                        },
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f'"{py_exe}" "{hook_script}" --event PreToolUse',
                                }
                            ],
                        },
                    ],
                }
            }
            settings_path.write_text(json.dumps(legacy_settings, indent=2) + "\n", encoding="utf-8")

            res = sa.sync_claude_hooks(settings_path, hook_script, apply=True)
            self.assertEqual(res.status, "updated")

            upgraded = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(len(upgraded["hooks"]["SessionStart"]), 1)
            self.assertEqual(len(upgraded["hooks"]["PreToolUse"]), 2)
            self.assertEqual(
                upgraded["hooks"]["SessionStart"][0]["hooks"][0]["command"],
                f'"{py_exe}" -I -S "{hook_script}" --event SessionStart',
            )
            self.assertEqual(
                upgraded["hooks"]["PreToolUse"][1]["hooks"][0]["command"],
                f'"{py_exe}" -I -S "{hook_script}" --event PreToolUse',
            )
            self.assertEqual(upgraded["hooks"]["PreToolUse"][0]["matcher"], "Write")

            # Idempotent on 2nd run
            res2 = sa.sync_claude_hooks(settings_path, hook_script, apply=True)
            self.assertEqual(res2.status, "up_to_date")

    def test_scan_roots_and_project_optimization_utf8_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "SampleServiceApp"
            p1.mkdir()
            (p1 / "SampleService.sln").write_text("", encoding="utf-8")
            (p1 / "CLAUDE.md").write_text(
                "# Règles projet — café & 日本語\n- Garder les invariants.\n",
                encoding="utf-8",
            )

            p2 = root / "SampleLuaProject"
            p2.mkdir()
            (p2 / "default.project.json").write_text("{}", encoding="utf-8")

            ignored = root / "node_modules" / "pkg"
            ignored.mkdir(parents=True)
            (ignored / "package.json").write_text("{}", encoding="utf-8")

            backup_dir = root / "backups" / "old_proj"
            backup_dir.mkdir(parents=True)
            (backup_dir / "pyproject.toml").write_text("", encoding="utf-8")

            found = sa.discover_projects([root])
            found_names = {p.name for p in found}
            self.assertEqual(found_names, {"SampleServiceApp", "SampleLuaProject"})

            for proj in found:
                res = sa.optimize_project(proj, apply=True)
                self.assertFalse(any(r.status == "error" for r in res))

            claude_txt = (p1 / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("# Règles projet — café & 日本語", claude_txt)
            self.assertIn(sa.MARKER_START, claude_txt)
            self.assertTrue((p1 / ".cursor" / "rules" / "token-shield.mdc").is_file())
            self.assertTrue((p1 / ".agents" / "rules" / "token-shield.md").is_file())
            self.assertIn(
                "alwaysApply: true",
                (p2 / ".cursor" / "rules" / "token-shield.mdc").read_text(encoding="utf-8"),
            )

            for proj in found:
                res2 = sa.optimize_project(proj, apply=True)
                self.assertTrue(all(r.status == "up_to_date" for r in res2), f"Drift: {res2}")

    def test_claude_hooks_session_start_opt_out_python3_pytest_and_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Opt-out via FASTNAV_AUTO_PROVISION=0
            opt_out_proj = Path(tmp) / "OptOutTool"
            opt_out_proj.mkdir()
            (opt_out_proj / "pyproject.toml").write_text("[project]\nname='optout'\n", encoding="utf-8")
            hook.handle_session_start(
                {"cwd": str(opt_out_proj)},
                env={"FASTNAV_AUTO_PROVISION": "0"},
            )
            self.assertFalse(hook.project_has_token_shield(opt_out_proj))
            self.assertFalse((opt_out_proj / "AGENTS.md").exists())

            # 2. Default SessionStart auto-provisions missing TOKEN_SHIELD markers
            proj = Path(tmp) / "Projet_Café"
            proj.mkdir()
            (proj / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            self.assertFalse(hook.project_has_token_shield(proj))
            hook.handle_session_start({"cwd": str(proj)}, env={})
            self.assertTrue(hook.project_has_token_shield(proj))
            self.assertTrue((proj / "AGENTS.md").is_file())

            # 3. Non-code dir is ignored
            empty_dir = Path(tmp) / "NotesOnly"
            empty_dir.mkdir()
            hook.handle_session_start({"cwd": str(empty_dir)}, env={})
            self.assertFalse((empty_dir / "AGENTS.md").exists())

            # 4. Standalone hook copy (without sync_agents.py in the same folder) works under -I -S
            isolated_dir = Path(tmp) / "isolated_hooks"
            isolated_dir.mkdir()
            copied_hook = isolated_dir / "claude_pretool_optimizer.py"
            shutil.copy2(SCRIPTS_DIR / "claude_pretool_optimizer.py", copied_hook)
            standalone_proj = Path(tmp) / "StandaloneProj"
            standalone_proj.mkdir()
            (standalone_proj / "Cargo.toml").write_text('[package]\nname="x"\n', encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(copied_hook), "--event", "SessionStart"],
                input=json.dumps({"cwd": str(standalone_proj)}, ensure_ascii=False),
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((standalone_proj / "AGENTS.md").is_file())

        fake_rtk = "/usr/local/bin/rtk"

        # PreToolUse with rtk present rewrites simple commands including python3 -m pytest & UTF-8 args
        for cmd in (
            "git status --short",
            "python -m pytest -q",
            "python3 -m pytest tests/ -k résumé",
            "python3.12 -m pytest -v",
            "cargo test --locked",
        ):
            out = hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": cmd, "timeout": 5000}},
                rtk_bin=fake_rtk,
                env={},
            )
            self.assertIsNotNone(out, f"Expected wrap for: {cmd}")
            assert out is not None
            hso = out["hookSpecificOutput"]
            assert isinstance(hso, dict)
            self.assertEqual(hso["hookEventName"], "PreToolUse")
            self.assertEqual(hso["permissionDecisionReason"], "FastNav Token Shield rtk compact")
            self.assertNotIn("permissionDecision", hso)
            updated = hso["updatedInput"]
            assert isinstance(updated, dict)
            self.assertEqual(updated["command"], f"rtk {cmd}")
            self.assertEqual(updated["timeout"], 5000)

        # Complex piped / redirected commands MUST NOT be touched
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "git diff | grep foo"}},
                rtk_bin=fake_rtk,
                env={},
            )
        )
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "python3 -m pytest > out.log 2>&1"}},
                rtk_bin=fake_rtk,
                env={},
            )
        )
        # Already prefixed with rtk -> untouched
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "rtk pytest -q"}},
                rtk_bin=fake_rtk,
                env={},
            )
        )
        # Fail-open when rtk missing -> transparent passthrough
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "dotnet test"}},
                rtk_bin="",
                env={},
            )
        )

    def test_rtk_allow_expanded_and_strict_blocklist(self) -> None:
        fake_rtk = "/usr/local/bin/rtk"

        allowed_cmds = [
            "git.exe status -sb",
            "git show HEAD~1 --stat",
            "git log -n 5 --oneline",
            "git branch",
            "git.exe branch -a",
            "git branch --all",
            "git branch -r",
            "git branch --remotes",
            "git branch -v",
            "git branch -vv",
            "git branch -a -vv",
            "git branch --list",
            "git branch --show-current",
            "gh pr view 42",
            "gh.exe pr list --state open",
            "gh issue status",
            "gh run checks 101",
            "gh pr diff 42",
            "cargo clippy --all-targets",
            "cargo.exe build --release",
            "cargo check",
            "dotnet build",
            "dotnet.exe test --no-build",
            "pytest.exe -q",
            "ruff check src/",
            "ruff format --check src/",
            "mypy src/",
            "vitest run",
            "jest --ci",
            "tsc --noEmit",
            "docker ps -a",
            "docker images",
            "docker logs api",
        ]
        for cmd in allowed_cmds:
            self.assertEqual(
                hook.maybe_wrap_with_rtk(cmd, rtk_bin=fake_rtk),
                f"rtk {cmd}",
                f"Expected rewrite for: {cmd}",
            )

        blocked_cmds = [
            "git branch -d old-branch",
            "git branch -D old-branch",
            "git branch -m old new",
            "git branch -M old new",
            "git branch -f main",
            "git branch -c a b",
            "git branch -C a b",
            "git branch -a -D old-branch",
            "git branch new-feature",
            "ruff format src/",
            "gh pr create --title x",
            "docker run alpine",
            "tree",
            "tree /f",
            "find . -name '*.py'",
            "wc -l README.md",
            "ls -la",
            "FOO=bar git status",
            "RUST_LOG=debug cargo test",
            "git status && echo ok",
            "git status || true",
            "git status; echo done",
            "git show $(echo HEAD)",
            "git show `echo HEAD`",
            "git diff > out.patch",
            "git status < /dev/null",
            "rtk git status",
            "rtk.exe cargo clippy",
        ]
        for cmd in blocked_cmds:
            self.assertIsNone(
                hook.maybe_wrap_with_rtk(cmd, rtk_bin=fake_rtk),
                f"Expected strict block for: {cmd}",
            )

    def test_rtk_opt_out_and_permission_decision_policy(self) -> None:
        fake_rtk = "/usr/local/bin/rtk"
        payload = {"tool_name": "Bash", "tool_input": {"command": "git status"}}

        # Opt-out via FASTNAV_RTK_REWRITE=0 / false / no / off
        for val in ("0", "false", "FALSE", "no", "off"):
            self.assertIsNone(
                hook.handle_pretool_use(
                    payload,
                    rtk_bin=fake_rtk,
                    env={"FASTNAV_RTK_REWRITE": val},
                )
            )

        # Default omits permissionDecision (respects Claude Code user ask/deny rules)
        default_out = hook.handle_pretool_use(payload, rtk_bin=fake_rtk, env={})
        self.assertIsNotNone(default_out)
        assert default_out is not None
        hso_default = default_out["hookSpecificOutput"]
        assert isinstance(hso_default, dict)
        self.assertEqual(hso_default["hookEventName"], "PreToolUse")
        self.assertEqual(hso_default["permissionDecisionReason"], "FastNav Token Shield rtk compact")
        self.assertEqual(hso_default["updatedInput"], {"command": "rtk git status"})
        self.assertNotIn("permissionDecision", hso_default)

        # Explicit opt-in via FASTNAV_HOOK_AUTO_ALLOW=1 emits permissionDecision="allow"
        allow_out = hook.handle_pretool_use(
            payload,
            rtk_bin=fake_rtk,
            env={"FASTNAV_HOOK_AUTO_ALLOW": "1"},
        )
        self.assertIsNotNone(allow_out)
        assert allow_out is not None
        hso_allow = allow_out["hookSpecificOutput"]
        assert isinstance(hso_allow, dict)
        self.assertEqual(hso_allow["permissionDecision"], "allow")
        self.assertEqual(hso_allow["permissionDecisionReason"], "FastNav Token Shield rtk compact")
        self.assertEqual(hso_allow["updatedInput"], {"command": "rtk git status"})

    def test_pretool_subprocess_isolated_no_site_and_lazy_imports(self) -> None:
        hook_script = SCRIPTS_DIR / "claude_pretool_optimizer.py"

        with tempfile.TemporaryDirectory() as tmp:
            fake_bin_dir = Path(tmp) / "bin"
            fake_bin_dir.mkdir()
            if os.name == "nt":
                fake_rtk = fake_bin_dir / "rtk.cmd"
                fake_rtk.write_text("@echo off\n", encoding="utf-8")
            else:
                fake_rtk = fake_bin_dir / "rtk"
                fake_rtk.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                fake_rtk.chmod(fake_rtk.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            sub_env = dict(os.environ)
            sub_env["PATH"] = str(fake_bin_dir) + os.pathsep + sub_env.get("PATH", "")
            sub_env.pop("FASTNAV_RTK_REWRITE", None)
            sub_env.pop("FASTNAV_HOOK_AUTO_ALLOW", None)

            payload_str = json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": "cargo clippy --all-targets"}}
            )

            # 1. Default PreToolUse under `python -I -S`
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(hook_script), "--event", "PreToolUse"],
                input=payload_str,
                text=True,
                encoding="utf-8",
                capture_output=True,
                env=sub_env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parsed = json.loads(proc.stdout.strip())
            hso = parsed["hookSpecificOutput"]
            self.assertEqual(hso["hookEventName"], "PreToolUse")
            self.assertEqual(hso["permissionDecisionReason"], "FastNav Token Shield rtk compact")
            self.assertEqual(hso["updatedInput"]["command"], "rtk cargo clippy --all-targets")
            self.assertNotIn("permissionDecision", hso)

            # 2. With FASTNAV_HOOK_AUTO_ALLOW=1
            allow_env = dict(sub_env)
            allow_env["FASTNAV_HOOK_AUTO_ALLOW"] = "1"
            proc_allow = subprocess.run(
                [sys.executable, "-I", "-S", str(hook_script), "--event", "PreToolUse"],
                input=payload_str,
                text=True,
                encoding="utf-8",
                capture_output=True,
                env=allow_env,
                check=False,
            )
            self.assertEqual(proc_allow.returncode, 0, proc_allow.stderr)
            self.assertEqual(
                json.loads(proc_allow.stdout.strip())["hookSpecificOutput"]["permissionDecision"],
                "allow",
            )

            # 3. With FASTNAV_RTK_REWRITE=0 -> empty stdout passthrough
            optout_env = dict(sub_env)
            optout_env["FASTNAV_RTK_REWRITE"] = "0"
            proc_optout = subprocess.run(
                [sys.executable, "-I", "-S", str(hook_script), "--event", "PreToolUse"],
                input=payload_str,
                text=True,
                encoding="utf-8",
                capture_output=True,
                env=optout_env,
                check=False,
            )
            self.assertEqual(proc_optout.returncode, 0, proc_optout.stderr)
            self.assertEqual(proc_optout.stdout.strip(), "")

            # 4. Verify PreToolUse hot path does not import heavy modules
            probe_code = (
                "import importlib.util, sys; "
                f"spec = importlib.util.spec_from_file_location('h', {str(hook_script)!r}); "
                "mod = importlib.util.module_from_spec(spec); "
                "spec.loader.exec_module(mod); "
                "mod.handle_pretool_use({'tool_name': 'Bash', 'tool_input': {'command': 'git status'}}, rtk_bin='/bin/rtk'); "
                "bad = [m for m in ('argparse', 'tempfile', 'shutil', 'pathlib', 'typing', 'sync_agents') if m in sys.modules]; "
                "assert not bad, f'Heavy modules loaded on PreToolUse: {bad}'"
            )
            proc_lazy = subprocess.run(
                [sys.executable, "-I", "-S", "-c", probe_code],
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc_lazy.returncode, 0, proc_lazy.stderr)

    def test_detect_default_binary_cross_platform(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            local_bin = fake_home / ".local" / "bin"
            local_bin.mkdir(parents=True)
            posix_bin = local_bin / "fast-nav-mcp"
            posix_bin.write_text("", encoding="utf-8")

            # Verify fallback to ~/.local/bin when target/release binary isn't matched
            if not (ROOT_DIR / "target" / "release" / "fast-nav-mcp").is_file():
                detected = sa.detect_default_binary(
                    home=fake_home,
                    is_windows=False,
                    which_fn=lambda _: None,
                )
                self.assertEqual(detected, posix_bin)

            # Verify module can load cleanly via importlib without side effects
            spec = importlib.util.spec_from_file_location("sync_check", SCRIPTS_DIR / "sync_agents.py")
            self.assertIsNotNone(spec)


if __name__ == "__main__":
    unittest.main()
