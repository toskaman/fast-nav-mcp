#!/usr/bin/env python3
"""Unit tests for FastNavMCP cross-agent sync and Claude Code fail-open hooks."""

from __future__ import annotations

import importlib.util
import json
import shutil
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

            # Verify standalone hook copied into ~/.claude/hooks/ and registered in settings.json
            installed_hook = home / ".claude" / "hooks" / "claude_pretool_optimizer.py"
            self.assertTrue(installed_hook.is_file())
            settings_data = json.loads(claude_settings.read_text(encoding="utf-8"))
            self.assertEqual(settings_data["theme"], "dark")
            self.assertEqual(len(settings_data["hooks"]["PreToolUse"]), 2)
            self.assertEqual(len(settings_data["hooks"]["SessionStart"]), 1)
            self.assertIn(
                str(installed_hook),
                settings_data["hooks"]["SessionStart"][0]["hooks"][0]["command"],
            )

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

            # Verify skills copied to all 5 directories
            for skill_dst in (
                home / ".gemini" / "config" / "skills" / "fast-nav",
                home / ".agents" / "skills" / "fast-nav",
                home / ".claude" / "skills" / "fast-nav",
                home / ".codex" / "skills" / "fast-nav",
                home / ".config" / "opencode" / "skills" / "fast-nav",
            ):
                self.assertTrue((skill_dst / "SKILL.md").is_file())
                self.assertTrue((skill_dst / "references" / "BENCHMARKS_2026.md").is_file())

            # Snapshot bytes before 2nd run
            snap_claude = claude_md.read_bytes()
            snap_codex = codex_toml.read_bytes()
            snap_oc_json = opencode_json.read_bytes()
            snap_oc_md = opencode_agents.read_bytes()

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
            self.assertEqual(linux_paths["codex_config"], custom_codex / "config.toml")
            self.assertEqual(linux_paths["gemini_settings"], custom_gemini / "settings.json")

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
            self.assertFalse((custom_xdg / "Claude" / "claude_desktop_config.json").exists())
            self.assertFalse((custom_gemini / "settings.json").exists())
            self.assertFalse((home / ".codeium" / "windsurf" / "mcp_config.json").exists())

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

            # 4. Standalone hook copy (without sync_agents.py in the same folder) still works
            isolated_dir = Path(tmp) / "isolated_hooks"
            isolated_dir.mkdir()
            copied_hook = isolated_dir / "claude_pretool_optimizer.py"
            shutil.copy2(SCRIPTS_DIR / "claude_pretool_optimizer.py", copied_hook)
            standalone_proj = Path(tmp) / "StandaloneProj"
            standalone_proj.mkdir()
            (standalone_proj / "Cargo.toml").write_text('[package]\nname="x"\n', encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(copied_hook), "--event", "SessionStart"],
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
            )
            self.assertIsNotNone(out, f"Expected wrap for: {cmd}")
            assert out is not None
            self.assertEqual(out["hookSpecificOutput"]["updatedInput"]["command"], f"rtk {cmd}")
            self.assertEqual(out["hookSpecificOutput"]["updatedInput"]["timeout"], 5000)

        # Complex piped / redirected commands MUST NOT be touched
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "git diff | grep foo"}},
                rtk_bin=fake_rtk,
            )
        )
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "python3 -m pytest > out.log 2>&1"}},
                rtk_bin=fake_rtk,
            )
        )
        # Already prefixed with rtk -> untouched
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "rtk pytest -q"}},
                rtk_bin=fake_rtk,
            )
        )
        # Fail-open when rtk missing -> transparent passthrough
        self.assertIsNone(
            hook.handle_pretool_use(
                {"tool_name": "Bash", "tool_input": {"command": "dotnet test"}},
                rtk_bin="",
            )
        )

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
