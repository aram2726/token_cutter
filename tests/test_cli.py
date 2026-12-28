"""Unit tests for token_cutter.cli."""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from token_cutter.cli import main


class TestCLI(unittest.TestCase):
    def _run_cli(self, argv: list[str], stdin_text: str = "") -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(sys, "stdin", io.StringIO(stdin_text)),
            patch.object(sys, "stdout", stdout),
            patch.object(sys, "stderr", stderr),
        ):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_stdin_code_safe_and_stats(self) -> None:
        raw = "def f():   \n    return 1  \n\n\n\nprint(f())  \n"
        code, out, err = self._run_cli(["--stats"], stdin_text=raw)
        self.assertEqual(code, 0)
        self.assertEqual(out, "def f():\n    return 1\n\nprint(f())\n")
        self.assertIn("[token-cutter]", err)
        self.assertIn("saved", err)

    def test_stdin_aggressive(self) -> None:
        raw = "  hello    world  \n\n\n   again   \n"
        code, out, err = self._run_cli(["-m", "aggressive"], stdin_text=raw)
        self.assertEqual(code, 0)
        self.assertEqual(out, "hello world\nagain\n")
        self.assertEqual(err, "")

    def test_stdin_markdown_mode(self) -> None:
        raw = "Line 1   \nLine 2\n\n\n\nPara 2 \n"
        code, out, err = self._run_cli(["-m", "markdown"], stdin_text=raw)
        self.assertEqual(code, 0)
        self.assertEqual(out, "Line 1  \nLine 2\n\nPara 2\n")
        self.assertEqual(err, "")

    def test_file_and_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "doc.txt"
            file_path.write_text("line1   \n\n\n\nline2   \n", encoding="utf-8")

            code, out, _ = self._run_cli([str(file_path)])
            self.assertEqual(code, 0)
            self.assertEqual(out, "line1\n\nline2\n")

            code, out, _ = self._run_cli(["--in-place", str(file_path)])
            self.assertEqual(code, 0)
            self.assertEqual(out, "")
            self.assertEqual(file_path.read_text(encoding="utf-8"), "line1\n\nline2\n")

    def test_missing_file_returns_nonzero(self) -> None:
        code, _, err = self._run_cli(["/nonexistent/path/to/file.txt"])
        self.assertEqual(code, 1)
        self.assertIn("file not found", err)

    def test_json_messages_mode(self) -> None:
        payload = {
            "model": "example",
            "messages": [
                {"role": "user", "content": "  Hello    LLM  \n\n\n  please   help  "},
                {"role": "tool", "content": "\x1b[32m  tool   out  \x1b[0m\n\n\n  end  "},
            ],
        }
        code, out, err = self._run_cli(
            ["-m", "aggressive", "--json-messages", "--stats"],
            stdin_text=json.dumps(payload),
        )
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed["messages"][0]["content"], "Hello LLM\nplease help")
        self.assertIn("[token-cutter]", err)

        # --tool-only leaves user/system messages untouched
        code_tool, out_tool, _ = self._run_cli(
            ["-m", "aggressive", "--strip-ansi", "--json-messages", "--tool-only"],
            stdin_text=json.dumps(payload),
        )
        self.assertEqual(code_tool, 0)
        parsed_tool = json.loads(out_tool)
        self.assertEqual(
            parsed_tool["messages"][0]["content"],
            "  Hello    LLM  \n\n\n  please   help  ",
        )
        self.assertEqual(parsed_tool["messages"][1]["content"], "tool out\nend")

    def test_exec_subcommand_compacts_output_and_preserves_exit_code(self) -> None:
        script = (
            "import sys;"
            "sys.stdout.write('\\x1b[32m  line1   \\x1b[0m\\n\\n\\n\\n  line2   \\n');"
            "sys.exit(3)"
        )
        code, out, err = self._run_cli(
            ["exec", "--stats", "--", sys.executable, "-c", script]
        )
        self.assertEqual(code, 3)
        self.assertEqual(out, "  line1\n\n  line2\n")
        self.assertIn("[token-cutter]", err)

    def test_exec_missing_command_returns_127(self) -> None:
        code, _, err = self._run_cli(["exec", "--", "definitely_nonexistent_cmd_xyz"])
        self.assertEqual(code, 127)
        self.assertIn("command not found", err)

    def test_exec_preserves_binary_output(self) -> None:
        script = "import sys; sys.stdout.buffer.write(b'PNG\\x00\\x01  raw  \\n')"
        code, out, _ = self._run_cli(["exec", "--", sys.executable, "-c", script])
        self.assertEqual(code, 0)
        self.assertIn("PNG\x00\x01  raw  ", out)

    def test_update_flag_pulls_from_git(self) -> None:
        fake_proc = type(
            "FakeProc",
            (),
            {"returncode": 0, "stdout": "Already up to date.\n", "stderr": ""},
        )()
        with (
            patch("token_cutter.cli.shutil.which", return_value="git"),
            patch("token_cutter.cli.subprocess.run", return_value=fake_proc) as mock_run,
        ):
            code, out, err = self._run_cli(["--update"])
        self.assertEqual(code, 0)
        self.assertIn("Already up to date.", out)
        self.assertEqual(err, "")
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[0], "git")
        self.assertEqual(cmd[-2:], ["pull", "--ff-only"])

    def test_update_without_git_repo_returns_error(self) -> None:
        with patch("token_cutter.cli._find_git_repo_root", return_value=None):
            code, _, err = self._run_cli(["--update"])
        self.assertEqual(code, 1)
        self.assertIn("no git repository was found", err)


if __name__ == "__main__":
    unittest.main()
