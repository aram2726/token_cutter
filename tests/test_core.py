"""Unit tests for token_cutter.core."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from token_cutter.core import (
    CutConfig,
    Mode,
    StreamCompactor,
    cut,
    cut_file,
    cut_with_stats,
    estimate_tokens,
)


class TestCoreCompaction(unittest.TestCase):
    def test_empty_string(self) -> None:
        self.assertEqual(cut(""), "")
        res = cut_with_stats("")
        self.assertEqual(res.original_chars, 0)
        self.assertEqual(res.chars_saved, 0)
        self.assertEqual(res.reduction_pct, 0.0)

    def test_code_safe_preserves_indentation_and_trims_bloat(self) -> None:
        src = (
            "\n\n"
            "def greet(name):   \n"
            "    if name:  \t \n"
            "        return f'Hi {name}'   \n"
            "\n\n\n\n"
            "    return 'Hi'   \n"
            "\n\n"
        )
        expected = (
            "def greet(name):\n"
            "    if name:\n"
            "        return f'Hi {name}'\n"
            "\n"
            "    return 'Hi'"
        )
        self.assertEqual(cut(src, mode=Mode.CODE_SAFE), expected)

    def test_code_safe_preserves_inline_alignment_by_default(self) -> None:
        src = "a   = 1   \nbb  = 2\n"
        self.assertEqual(cut(src, mode="code-safe"), "a   = 1\nbb  = 2")

    def test_code_safe_with_inline_collapse_protects_code_blocks(self) -> None:
        src = (
            "Hello     world    from   prose.\n"
            "\n\n\n"
            "```python\n"
            "x   =   1    \n"
            "    y  =  2\n"
            "```\n"
            "\n\n"
            "After     fence.\n"
        )
        cfg = CutConfig.for_mode(Mode.CODE_SAFE, collapse_inline_spaces=True)
        expected = (
            "Hello world from prose.\n"
            "\n"
            "```python\n"
            "x   =   1\n"
            "    y  =  2\n"
            "```\n"
            "\n"
            "After fence."
        )
        self.assertEqual(cut(src, config=cfg), expected)

    def test_aggressive_mode_strips_indent_inline_and_blank_lines(self) -> None:
        src = (
            "\n\n"
            "    Hello    \t   world   \n"
            "\n\n\n"
            "      Second    line   \n"
            "\n"
        )
        expected = "Hello world\nSecond line"
        self.assertEqual(cut(src, mode=Mode.AGGRESSIVE), expected)

    def test_aggressive_with_collapse_newlines(self) -> None:
        src = "  Line   one \n\n  Line   two  \n  Line   three "
        cfg = CutConfig.for_mode(Mode.AGGRESSIVE, collapse_newlines=True)
        self.assertEqual(cut(src, config=cfg), "Line one Line two Line three")

    def test_collapse_newlines_preserving_fences(self) -> None:
        src = (
            "Intro   line 1\n"
            "Intro   line 2\n"
            "```sh\n"
            "echo   a\n"
            "echo   b\n"
            "```\n"
            "Outro   line\n"
        )
        cfg = CutConfig.for_mode(
            Mode.AGGRESSIVE,
            preserve_code_blocks=True,
            collapse_newlines=True,
        )
        expected = (
            "Intro line 1 Intro line 2\n"
            "```sh\n"
            "echo   a\n"
            "echo   b\n"
            "```\n"
            "Outro line"
        )
        self.assertEqual(cut(src, config=cfg), expected)

    def test_crlf_and_unicode_whitespace_normalization(self) -> None:
        src = "\ufeffHello\u00a0\u00a0world\u200b!\r\n\r\n\r\nNext\u3000line\r\n"
        expected = "Hello  world!\n\nNext line"
        self.assertEqual(cut(src, mode=Mode.CODE_SAFE), expected)
        self.assertEqual(cut(src, mode=Mode.AGGRESSIVE), "Hello world!\nNext line")

    def test_strip_ansi_escape_sequences(self) -> None:
        src = "\x1b[32mPASS\x1b[0m   \n\n\n\x1b[31mFAIL\x1b[0m  \n"
        cfg = CutConfig.for_tool_output(Mode.CODE_SAFE)
        self.assertEqual(cut(src, config=cfg), "PASS\n\nFAIL")

    def test_dedent_common_indent(self) -> None:
        src = "        def foo():\n            return 1\n"
        cfg = CutConfig.for_mode(Mode.CODE_SAFE, dedent_common_indent=True)
        self.assertEqual(cut(src, config=cfg), "def foo():\n    return 1")

    def test_invalid_mode_or_max_blank_lines(self) -> None:
        with self.assertRaises(ValueError):
            Mode.coerce("invalid-mode")
        with self.assertRaises(ValueError):
            CutConfig(max_blank_lines=-1)

    def test_cut_with_stats_and_custom_counter(self) -> None:
        src = "hello     \n\n\n\n   world     "
        res = cut_with_stats(src, mode=Mode.AGGRESSIVE)
        self.assertEqual(res.text, "hello\nworld")
        self.assertGreater(res.chars_saved, 0)
        self.assertGreater(res.estimated_tokens_saved, 0)
        self.assertGreater(res.reduction_pct, 40.0)

        custom_res = cut_with_stats(src, mode=Mode.AGGRESSIVE, token_counter=len)
        self.assertEqual(custom_res.estimated_tokens_before, len(src))
        self.assertEqual(custom_res.estimated_tokens_after, len(res.text))
        self.assertEqual(estimate_tokens(""), 0)

    def test_cut_file_read_and_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "sample.py"
            path.write_text("x = 1   \n\n\n\ny = 2   \n", encoding="utf-8")

            preview = cut_file(path, in_place=False)
            self.assertEqual(preview.text, "x = 1\n\ny = 2")
            # File untouched when in_place=False
            self.assertIn("   \n", path.read_text(encoding="utf-8"))

            written = cut_file(path, in_place=True)
            self.assertEqual(written.text, "x = 1\n\ny = 2\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "x = 1\n\ny = 2\n")

    def test_code_safe_preserves_unified_diff_context_lines(self) -> None:
        diff = (
            "--- a/app.py\n"
            "+++ b/app.py\n"
            "@@ -1,4 +1,4 @@\n"
            " def a():\n"
            " \n"
            "-    return 1   \n"
            "+    return 2   \n"
            " \n"
        )
        out = cut(diff, mode=Mode.CODE_SAFE)
        lines = out.split("\n")
        # Empty context lines (" ") inside @@ hunk stay a single space for `git apply`
        self.assertEqual(lines[4], " ")
        self.assertEqual(lines[7], " ")
        # Trailing whitespace on changed lines is still stripped
        self.assertEqual(lines[5], "-    return 1")
        self.assertEqual(lines[6], "+    return 2")

    def test_stream_compactor_matches_cut(self) -> None:
        raw_lines = [
            "\n",
            "   \n",
            "\x1b[32m  line1   \x1b[0m\n",
            "\n",
            "\n",
            "\n",
            "  line2   \n",
            "\n",
            "\n",
        ]
        cfg = CutConfig.for_tool_output(Mode.CODE_SAFE)
        compactor = StreamCompactor(config=cfg)
        emitted = "".join(compactor.feed_line(line) for line in raw_lines) + compactor.finish()
        self.assertEqual(emitted, "  line1\n\n  line2\n")
        summary = compactor.to_result()
        self.assertGreater(summary.chars_saved, 0)

    def test_markdown_mode_preserves_paragraphs_hard_breaks_and_indent(self) -> None:
        src = (
            "Paragraph 1 line 1 \n"
            "Paragraph 1 hard break   \n"
            "Paragraph 1 line 3\n"
            "\n\n\n"
            "Paragraph 2\n"
            "\n"
            "  - nested item  \n"
            "    - deeper item\n"
            "\n"
            "```python\n"
            "x = 1   \n"
            "    y = 2  \n"
            "```\n"
        )
        expected = (
            "Paragraph 1 line 1\n"
            "Paragraph 1 hard break  \n"
            "Paragraph 1 line 3\n"
            "\n"
            "Paragraph 2\n"
            "\n"
            "  - nested item  \n"
            "    - deeper item\n"
            "\n"
            "```python\n"
            "x = 1\n"
            "    y = 2\n"
            "```"
        )
        self.assertEqual(cut(src, mode=Mode.MARKDOWN), expected)

        # StreamCompactor matches cut() for Markdown hard breaks & paragraph breaks
        compactor = StreamCompactor(mode=Mode.MARKDOWN)
        streamed = (
            "".join(compactor.feed_line(line) for line in src.splitlines(keepends=True))
            + compactor.finish()
        )
        self.assertEqual(streamed, expected + "\n")

    def test_markdown_hard_break_preserved_with_collapse_inline_and_newlines(self) -> None:
        src = (
            "Para 1   soft 1\n"
            "Para 1   hard   \n"
            "Para 1   after hard\n"
            "\n\n\n"
            "Para 2   line 1\n"
            "Para 2   line 2\n"
        )
        cfg = CutConfig.for_mode(
            Mode.MARKDOWN,
            collapse_inline_spaces=True,
            collapse_newlines=True,
        )
        expected = (
            "Para 1 soft 1 Para 1 hard  \n"
            "Para 1 after hard\n"
            "\n"
            "Para 2 line 1 Para 2 line 2"
        )
        self.assertEqual(cut(src, config=cfg), expected)


if __name__ == "__main__":
    unittest.main()
