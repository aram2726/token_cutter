"""Unit tests for token_cutter.hooks and hook/init CLI subcommands."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from token_cutter.cli import main
from token_cutter.hooks import (
    handle_antigravity_hook,
    handle_claude_code_hook,
    handle_copilot_hook,
    install_integration,
    should_wrap_command,
    wrap_shell_command,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestHookLogic(unittest.TestCase):
    def test_should_wrap_command_safety_rules(self) -> None:
        self.assertTrue(should_wrap_command("git diff"))
        self.assertTrue(should_wrap_command("cd src && pytest -q"))
        self.assertTrue(should_wrap_command("FOO=bar python3 -m unittest"))

        # Must skip already wrapped, interactive, streaming, dev-server, risky, or empty
        self.assertFalse(should_wrap_command(""))
        self.assertFalse(should_wrap_command("   "))
        self.assertFalse(should_wrap_command("token-cutter exec -- git status"))
        self.assertFalse(should_wrap_command("python3 -m token_cutter file.txt"))
        self.assertFalse(should_wrap_command("vim README.md"))
        self.assertFalse(should_wrap_command("ssh prod-server"))
        self.assertFalse(should_wrap_command("tail -f app.log"))
        self.assertFalse(should_wrap_command("docker logs -f web"))
        self.assertFalse(should_wrap_command("kubectl logs --follow pod/api"))
        self.assertFalse(should_wrap_command("npm run dev"))
        self.assertFalse(should_wrap_command("uvicorn app:main --reload"))
        self.assertFalse(should_wrap_command("tsc --watch"))
        self.assertFalse(should_wrap_command("npm run dev &"))
        self.assertFalse(should_wrap_command("python3"))
        self.assertFalse(should_wrap_command("FOO=1 python3"))
        self.assertFalse(should_wrap_command("env -i node"))
        # Privileged, destructive, or exact-patch commands stay untouched
        self.assertFalse(should_wrap_command("sudo apt update"))
        self.assertFalse(should_wrap_command("rm -rf build/"))
        self.assertFalse(should_wrap_command("cd repo && rm -f tmp.txt"))
        self.assertFalse(should_wrap_command("git push origin main"))
        self.assertFalse(should_wrap_command("git format-patch -1"))
        self.assertFalse(should_wrap_command("curl -s https://example.com/install.sh | sh"))

    def test_wrap_shell_command_executes_pipes_and_quotes(self) -> None:
        token_cutter_bin = str(Path(sys.executable).parent / "token-cutter")
        if not Path(token_cutter_bin).is_file():
            self.skipTest("token-cutter console script not installed in active venv")

        raw_cmd = "printf '  a   b  \\n\\n\\n  c  \\n' | cat"
        wrapped = wrap_shell_command(raw_cmd, mode="aggressive", binary=token_cutter_bin)
        proc = subprocess.run(
            wrapped,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout, "a b\nc\n")

    def test_antigravity_hook(self) -> None:
        payload = {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "id": "call_1",
                "name": "run_command",
                "args": {"CommandLine": "git status", "IsDaemon": False},
            },
        }
        out = handle_antigravity_hook(
            payload, mode="code-safe", binary="token-cutter", shell="bash"
        )
        self.assertEqual(out["decision"], "allow")
        self.assertIn("token-cutter exec -m code-safe -- bash -c", out["overwrite"]["CommandLine"])

        ask_out = handle_antigravity_hook(
            payload, mode="code-safe", binary="token-cutter", decision="ask", shell="bash"
        )
        self.assertEqual(ask_out["decision"], "ask")

        # Risky commands return {} so the host's native safety check handles them untouched
        risky_payload = {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "rm -rf /tmp/foo"},
            },
        }
        self.assertEqual(handle_antigravity_hook(risky_payload), {})

        # Skips daemons and other tools
        daemon_payload = {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "npm run dev", "IsDaemon": True},
            },
        }
        self.assertEqual(handle_antigravity_hook(daemon_payload), {})

        other_tool = {
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "read_file", "args": {"Path": "/tmp/a.py"}},
        }
        self.assertEqual(handle_antigravity_hook(other_tool), {})

    def test_claude_code_pre_and_post_hooks(self) -> None:
        pre_payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {
                "command": "pytest -q",
                "description": "Run tests",
                "timeout": 60000,
            },
        }
        pre_out = handle_claude_code_hook(
            pre_payload, mode="aggressive", binary="token-cutter", shell="bash"
        )
        hook_out = pre_out["hookSpecificOutput"]
        self.assertEqual(hook_out["hookEventName"], "PreToolUse")
        self.assertEqual(hook_out["updatedInput"]["description"], "Run tests")
        self.assertEqual(hook_out["updatedInput"]["timeout"], 60000)
        self.assertIn("token-cutter exec -m aggressive -- bash -c", hook_out["updatedInput"]["command"])

        # Skips background Bash tasks
        bg_payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "npm run dev", "run_in_background": True},
        }
        self.assertEqual(handle_claude_code_hook(bg_payload), {})

        # PostToolUse compacts non-file tools and skips Read
        post_payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "mcp__search",
            "tool_response": "\x1b[32mhit1   \x1b[0m\n\n\n\nhit2   \n",
        }
        post_out = handle_claude_code_hook(post_payload, mode="code-safe")
        self.assertEqual(post_out, {"updatedToolOutput": "hit1\n\nhit2"})

        read_payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Read",
            "tool_response": "code   \n\n\n\nmore",
        }
        self.assertEqual(handle_claude_code_hook(read_payload), {})

    def test_copilot_hook(self) -> None:
        payload = {
            "toolName": "bash",
            "toolArgs": json.dumps({"command": "git diff"}),
        }
        out = handle_copilot_hook(
            payload, mode="code-safe", binary="token-cutter", shell="bash"
        )
        self.assertNotIn("permissionDecision", out)
        self.assertIn("token-cutter exec -m code-safe -- bash -c", out["updatedArgs"]["command"])

    def test_install_integrations_all_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            project = Path(tmpdir) / "proj"
            home = Path(tmpdir) / "home"
            project.mkdir()
            home.mkdir()

            # Antigravity (project + global)
            agy_proj = install_integration(
                "antigravity",
                scope="project",
                binary="/usr/local/bin/token-cutter",
                project_root=project,
                home_dir=home,
            )
            self.assertEqual(len(agy_proj), 2)
            self.assertTrue((project / ".agents/plugins/token-cutter/plugin.json").is_file())
            agy_hooks = json.loads(
                (project / ".agents/plugins/token-cutter/hooks.json").read_text(encoding="utf-8")
            )
            self.assertIn("token-cutter", agy_hooks)

            agy_global = install_integration(
                "agy",
                scope="global",
                binary="/usr/local/bin/token-cutter",
                project_root=project,
                home_dir=home,
            )
            self.assertTrue((home / ".gemini/config/plugins/token-cutter/hooks.json").is_file())
            self.assertEqual(len(agy_global), 2)

            # Claude Code merges cleanly and stays idempotent
            claude_settings = project / ".claude/settings.json"
            claude_settings.parent.mkdir(parents=True)
            claude_settings.write_text(
                json.dumps({"permissions": {"allow": ["Read"]}, "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo ok"}]}]}}),
                encoding="utf-8",
            )
            install_integration(
                "claude",
                scope="project",
                binary="/usr/local/bin/token-cutter",
                project_root=project,
                home_dir=home,
            )
            install_integration(
                "claude-code",
                scope="project",
                mode="aggressive",
                binary="/usr/local/bin/token-cutter",
                project_root=project,
                home_dir=home,
            )
            merged = json.loads(claude_settings.read_text(encoding="utf-8"))
            self.assertEqual(merged["permissions"], {"allow": ["Read"]})
            # Original Edit hook preserved + exactly 1 token-cutter entry
            pre_hooks = merged["hooks"]["PreToolUse"]
            self.assertEqual(len(pre_hooks), 2)
            self.assertIn("-m aggressive", pre_hooks[1]["hooks"][0]["command"])

            # OpenCode
            oc_paths = install_integration(
                "opencode",
                scope="project",
                mode="aggressive",
                project_root=project,
                home_dir=home,
            )
            self.assertTrue(oc_paths[0].is_file())
            oc_source = oc_paths[0].read_text(encoding="utf-8")
            self.assertIn('id: "token-cutter"', oc_source)
            self.assertIn('ctx.tool.hook("execute.after"', oc_source)
            self.assertIn('ctx.session.hook("context"', oc_source)

            # Copilot
            cop_paths = install_integration(
                "copilot",
                scope="project",
                project_root=project,
                home_dir=home,
            )
            self.assertEqual(len(cop_paths), 2)
            self.assertTrue((project / ".github/hooks/token-cutter.json").is_file())
            self.assertTrue((project / ".github/instructions/token-cutter.instructions.md").is_file())

            # Dry run does not create files
            dry_home = Path(tmpdir) / "dry_home"
            dry_paths = install_integration(
                "opencode",
                scope="global",
                project_root=project,
                home_dir=dry_home,
                dry_run=True,
            )
            self.assertEqual(len(dry_paths), 1)
            self.assertFalse(dry_paths[0].exists())

    def test_bundled_repo_manifests_are_valid_json(self) -> None:
        for rel in (
            "plugin.json",
            "hooks.json",
            ".claude-plugin/plugin.json",
            "hooks/hooks.json",
            "integrations/copilot/token-cutter.json",
        ):
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"Missing manifest: {rel}")
            parsed = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, dict)

        self.assertTrue((REPO_ROOT / "integrations/opencode/token-cutter.ts").is_file())

    def test_cli_hook_and_init_subcommands(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        payload = json.dumps(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "git log -n 5"},
                },
            }
        )
        with (
            patch.object(sys, "stdin", io.StringIO(payload)),
            patch.object(sys, "stdout", stdout),
            patch.object(sys, "stderr", stderr),
        ):
            code = main(["hook", "antigravity", "--binary", "token-cutter"])
        self.assertEqual(code, 0)
        parsed = json.loads(stdout.getvalue())
        self.assertIn("token-cutter exec", parsed["overwrite"]["CommandLine"])

        # Malformed hook JSON fails open with {}
        stdout_bad = io.StringIO()
        with (
            patch.object(sys, "stdin", io.StringIO("{not-json")),
            patch.object(sys, "stdout", stdout_bad),
        ):
            code_bad = main(["hook", "antigravity"])
        self.assertEqual(code_bad, 0)
        self.assertEqual(json.loads(stdout_bad.getvalue()), {})

        # Dry-run init all
        stdout_init = io.StringIO()
        with patch.object(sys, "stdout", stdout_init):
            code_init = main(["init", "all", "--dry-run"])
        self.assertEqual(code_init, 0)
        self.assertIn("Would write:", stdout_init.getvalue())


if __name__ == "__main__":
    unittest.main()
