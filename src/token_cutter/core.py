"""Core whitespace compaction engine for token_cutter."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import math
from pathlib import Path
import re
import textwrap
from typing import Callable

# ANSI CSI / OSC / simple escape sequences (common in CLI tool outputs)
_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)

# Unusual Unicode horizontal whitespace characters that can inflate BPE token counts
_UNICODE_SPACES_RE = re.compile(
    "[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]"
)

# Zero-width characters & BOM (typically invisible noise)
_ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")

# Markdown fenced code block delimiter (3+ backticks or tildes with optional indent)
_FENCE_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")

# Unified diff hunk header (e.g. @@ -1,5 +1,6 @@)
_DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")

# Horizontal whitespace runs
_INLINE_WS_RE = re.compile(r"[ \t]{2,}")
_TRAILING_WS_RE = re.compile(r"[ \t]+$")
_LEADING_WS_RE = re.compile(r"^([ \t]*)(.*)$")

TokenCounter = Callable[[str], int]


class Mode(str, Enum):
    """Preset whitespace compaction modes."""

    CODE_SAFE = "code-safe"
    MARKDOWN = "markdown"
    AGGRESSIVE = "aggressive"

    @classmethod
    def coerce(cls, value: Mode | str) -> Mode:
        if isinstance(value, cls):
            return value
        normalized = str(value).strip().lower().replace("_", "-")
        try:
            return cls(normalized)
        except ValueError as exc:
            valid = ", ".join(m.value for m in cls)
            raise ValueError(
                f"Invalid mode {value!r}. Expected one of: {valid}"
            ) from exc


@dataclass(frozen=True)
class CutConfig:
    """Configuration controlling how whitespace is compacted."""

    mode: Mode = Mode.CODE_SAFE
    max_blank_lines: int = 1
    strip_trailing_whitespace: bool = True
    strip_outer_whitespace: bool = True
    preserve_indentation: bool = True
    collapse_inline_spaces: bool = False
    collapse_newlines: bool = False
    preserve_code_blocks: bool = True
    preserve_diff_context: bool = True
    preserve_markdown_breaks: bool = False
    normalize_unicode_spaces: bool = True
    strip_ansi: bool = False
    dedent_common_indent: bool = False
    keep_final_newline: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", Mode.coerce(self.mode))
        if self.max_blank_lines < 0:
            raise ValueError("max_blank_lines must be >= 0")

    @classmethod
    def for_mode(cls, mode: Mode | str = Mode.CODE_SAFE, **overrides: object) -> CutConfig:
        """Create a preset config for a mode with optional field overrides."""
        resolved = Mode.coerce(mode)
        if resolved is Mode.CODE_SAFE:
            base = cls(
                mode=Mode.CODE_SAFE,
                max_blank_lines=1,
                strip_trailing_whitespace=True,
                strip_outer_whitespace=True,
                preserve_indentation=True,
                collapse_inline_spaces=False,
                collapse_newlines=False,
                preserve_code_blocks=True,
                preserve_diff_context=True,
                preserve_markdown_breaks=False,
                normalize_unicode_spaces=True,
                strip_ansi=False,
                dedent_common_indent=False,
                keep_final_newline=False,
            )
        elif resolved is Mode.MARKDOWN:
            base = cls(
                mode=Mode.MARKDOWN,
                max_blank_lines=1,
                strip_trailing_whitespace=True,
                strip_outer_whitespace=True,
                preserve_indentation=True,
                collapse_inline_spaces=False,
                collapse_newlines=False,
                preserve_code_blocks=True,
                preserve_diff_context=True,
                preserve_markdown_breaks=True,
                normalize_unicode_spaces=True,
                strip_ansi=False,
                dedent_common_indent=False,
                keep_final_newline=False,
            )
        else:
            base = cls(
                mode=Mode.AGGRESSIVE,
                max_blank_lines=0,
                strip_trailing_whitespace=True,
                strip_outer_whitespace=True,
                preserve_indentation=False,
                collapse_inline_spaces=True,
                collapse_newlines=False,
                preserve_code_blocks=False,
                preserve_diff_context=False,
                preserve_markdown_breaks=False,
                normalize_unicode_spaces=True,
                strip_ansi=False,
                dedent_common_indent=False,
                keep_final_newline=False,
            )
        if overrides:
            return replace(base, **overrides)  # type: ignore[arg-type]
        return base

    @classmethod
    def for_tool_output(
        cls,
        mode: Mode | str = Mode.CODE_SAFE,
        **overrides: object,
    ) -> CutConfig:
        """Preset tuned for shell/tool outputs (also strips ANSI codes by default)."""
        defaults: dict[str, object] = {"strip_ansi": True}
        defaults.update(overrides)
        return cls.for_mode(mode, **defaults)


def estimate_tokens(text: str) -> int:
    """Fast dependency-free token count estimate (~4 chars per token for English/code).

    Runs of whitespace often tokenize into multiple tokens or break subword merges,
    so character-based estimation provides a conservative lower-bound savings signal.
    Callers needing exact model-specific counts can pass a custom `token_counter`.
    """
    if not text:
        return 0
    return math.ceil(len(text) / 4)


@dataclass(frozen=True)
class CutResult:
    """Compacted text along with character and estimated token savings."""

    text: str
    original_chars: int
    compacted_chars: int
    estimated_tokens_before: int
    estimated_tokens_after: int

    @property
    def chars_saved(self) -> int:
        return self.original_chars - self.compacted_chars

    @property
    def estimated_tokens_saved(self) -> int:
        return max(0, self.estimated_tokens_before - self.estimated_tokens_after)

    @property
    def reduction_pct(self) -> float:
        if self.original_chars == 0:
            return 0.0
        return (self.chars_saved / self.original_chars) * 100.0


def _resolve_config(
    mode: Mode | str = Mode.CODE_SAFE,
    config: CutConfig | None = None,
) -> CutConfig:
    if config is not None:
        return config
    return CutConfig.for_mode(mode)


def _compact_line(
    line: str,
    *,
    preserve_indentation: bool,
    collapse_inline_spaces: bool,
    strip_trailing_whitespace: bool,
    preserve_markdown_breaks: bool = False,
) -> str:
    has_markdown_hard_break = (
        preserve_markdown_breaks
        and strip_trailing_whitespace
        and line.strip(" \t") != ""
        and line.endswith("  ")
    )

    if strip_trailing_whitespace:
        line = _TRAILING_WS_RE.sub("", line)

    if not line:
        return ""

    if not preserve_indentation:
        line = line.lstrip(" \t")
        if collapse_inline_spaces:
            line = _INLINE_WS_RE.sub(" ", line)
    elif collapse_inline_spaces:
        match = _LEADING_WS_RE.match(line)
        if match is not None:
            indent, body = match.group(1), match.group(2)
            body = _INLINE_WS_RE.sub(" ", body)
            line = f"{indent}{body}"

    if has_markdown_hard_break:
        return f"{line}  "

    return line


def cut(
    text: str,
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    config: CutConfig | None = None,
) -> str:
    """Remove redundant whitespace from ``text`` according to ``mode`` or ``config``."""
    if not text:
        return ""

    cfg = _resolve_config(mode, config)
    had_trailing_newline = text.endswith("\n") or text.endswith("\r")

    processed = text.replace("\r\n", "\n").replace("\r", "\n")

    if cfg.strip_ansi:
        processed = _ANSI_RE.sub("", processed)

    if cfg.normalize_unicode_spaces:
        processed = _ZERO_WIDTH_RE.sub("", processed)
        processed = _UNICODE_SPACES_RE.sub(" ", processed)

    if cfg.dedent_common_indent:
        processed = textwrap.dedent(processed)

    raw_lines = processed.split("\n")
    out_lines: list[str] = []

    in_fence = False
    fence_char = ""
    fence_len = 0
    in_diff_hunk = False
    consecutive_blank = 0

    for raw_line in raw_lines:
        is_fence_line = False
        if cfg.preserve_code_blocks:
            fence_match = _FENCE_RE.match(raw_line)
            if fence_match is not None:
                marker = fence_match.group(2)
                trailing_info = fence_match.group(3).strip()
                if not in_fence:
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    is_fence_line = True
                elif (
                    marker[0] == fence_char
                    and len(marker) >= fence_len
                    and trailing_info == ""
                ):
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
                    is_fence_line = True

        if cfg.preserve_diff_context and not in_fence:
            if _DIFF_HUNK_RE.match(raw_line):
                in_diff_hunk = True
            elif in_diff_hunk and raw_line and raw_line[0] not in (" ", "+", "-", "\\"):
                in_diff_hunk = False

        # Preserve empty unified-diff context lines (" ") so `git apply` / `patch` remain valid
        if cfg.preserve_diff_context and in_diff_hunk and raw_line == " ":
            consecutive_blank = 0
            out_lines.append(" ")
            continue

        protected_code_line = cfg.preserve_code_blocks and (in_fence or is_fence_line)

        if protected_code_line:
            line = _compact_line(
                raw_line,
                preserve_indentation=True,
                collapse_inline_spaces=False,
                strip_trailing_whitespace=cfg.strip_trailing_whitespace,
                preserve_markdown_breaks=False,
            )
        else:
            line = _compact_line(
                raw_line,
                preserve_indentation=cfg.preserve_indentation,
                collapse_inline_spaces=cfg.collapse_inline_spaces,
                strip_trailing_whitespace=cfg.strip_trailing_whitespace,
                preserve_markdown_breaks=cfg.preserve_markdown_breaks,
            )

        is_blank = line.strip(" \t") == ""
        if is_blank:
            consecutive_blank += 1
            if consecutive_blank <= cfg.max_blank_lines:
                out_lines.append("")
        else:
            consecutive_blank = 0
            out_lines.append(line)

    if cfg.strip_outer_whitespace:
        while out_lines and out_lines[0] == "":
            out_lines.pop(0)
        while out_lines and out_lines[-1] == "":
            out_lines.pop()

    if cfg.collapse_newlines and not cfg.preserve_code_blocks:
        result = " ".join(line for line in out_lines if line)
    elif cfg.collapse_newlines:
        # Collapse newlines only outside fenced code blocks, preserving paragraph breaks
        result = _collapse_newlines_preserving_fences(
            out_lines,
            preserve_markdown_breaks=cfg.preserve_markdown_breaks,
        )
    else:
        result = "\n".join(out_lines)

    if cfg.keep_final_newline and had_trailing_newline and result and not result.endswith("\n"):
        result += "\n"

    return result


def _collapse_newlines_preserving_fences(
    lines: list[str],
    *,
    preserve_markdown_breaks: bool = False,
) -> str:
    """Join soft-wrapped prose lines with spaces while preserving paragraph breaks and code fences."""
    segments: list[str] = []
    prose_buf: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    def flush_prose() -> None:
        if prose_buf:
            segments.append(" ".join(prose_buf))
            prose_buf.clear()

    for line in lines:
        fence_match = _FENCE_RE.match(line)
        if fence_match is not None:
            marker = fence_match.group(2)
            trailing_info = fence_match.group(3).strip()
            if not in_fence:
                flush_prose()
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                segments.append(line)
                continue
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and trailing_info == ""
            ):
                in_fence = False
                fence_char = ""
                fence_len = 0
                segments.append(line)
                continue

        if in_fence:
            segments.append(line)
        elif line:
            prose_buf.append(line)
            if preserve_markdown_breaks and line.endswith("  "):
                flush_prose()
        else:
            flush_prose()
            if segments and segments[-1] != "":
                segments.append("")

    flush_prose()
    while segments and segments[-1] == "":
        segments.pop()
    return "\n".join(segments)


def cut_with_stats(
    text: str,
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    config: CutConfig | None = None,
    token_counter: TokenCounter = estimate_tokens,
) -> CutResult:
    """Compact ``text`` and return both the compacted text and savings metrics."""
    compacted = cut(text, mode=mode, config=config)
    return CutResult(
        text=compacted,
        original_chars=len(text),
        compacted_chars=len(compacted),
        estimated_tokens_before=token_counter(text),
        estimated_tokens_after=token_counter(compacted),
    )


def cut_file(
    path: str | Path,
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    config: CutConfig | None = None,
    in_place: bool = False,
    encoding: str = "utf-8",
    token_counter: TokenCounter = estimate_tokens,
) -> CutResult:
    """Read a text file, compact its whitespace, and optionally write it back in place."""
    file_path = Path(path)
    original = file_path.read_text(encoding=encoding)
    cfg = _resolve_config(mode, config)
    if in_place and not cfg.keep_final_newline and original.endswith("\n"):
        cfg = replace(cfg, keep_final_newline=True)
    result = cut_with_stats(original, config=cfg, token_counter=token_counter)
    if in_place and result.text != original:
        file_path.write_text(result.text, encoding=encoding)
    return result


class StreamCompactor:
    """Incremental O(1)-memory line-by-line whitespace compactor for streaming outputs.

    Produces line-for-line output matching ``cut()`` while emitting lines as soon as
    they arrive (deferring only bounded consecutive blank lines so outer blank lines
    can be stripped without buffering the whole stream).
    """

    def __init__(
        self,
        *,
        mode: Mode | str = Mode.CODE_SAFE,
        config: CutConfig | None = None,
        token_counter: TokenCounter = estimate_tokens,
    ) -> None:
        self.config: CutConfig = _resolve_config(mode, config)
        self.token_counter: TokenCounter = token_counter
        self._in_fence = False
        self._fence_char = ""
        self._fence_len = 0
        self._in_diff_hunk = False
        self._seen_content = False
        self._pending_blanks = 0
        self._emitted_any = False
        self.original_chars = 0
        self.compacted_chars = 0
        self.estimated_tokens_before = 0
        self.estimated_tokens_after = 0

    def _emit_chunk(self, text: str) -> str:
        self.compacted_chars += len(text)
        self.estimated_tokens_after += self.token_counter(text)
        return text

    def feed_line(self, raw_line: str) -> str:
        """Process one line (with or without trailing newline) and return text ready to emit."""
        self.original_chars += len(raw_line)
        self.estimated_tokens_before += self.token_counter(raw_line)

        line_body = raw_line.rstrip("\r\n")
        cfg = self.config

        if cfg.strip_ansi:
            line_body = _ANSI_RE.sub("", line_body)
        if cfg.normalize_unicode_spaces:
            line_body = _ZERO_WIDTH_RE.sub("", line_body)
            line_body = _UNICODE_SPACES_RE.sub(" ", line_body)

        is_fence_line = False
        if cfg.preserve_code_blocks:
            fence_match = _FENCE_RE.match(line_body)
            if fence_match is not None:
                marker = fence_match.group(2)
                trailing_info = fence_match.group(3).strip()
                if not self._in_fence:
                    self._in_fence = True
                    self._fence_char = marker[0]
                    self._fence_len = len(marker)
                    is_fence_line = True
                elif (
                    marker[0] == self._fence_char
                    and len(marker) >= self._fence_len
                    and trailing_info == ""
                ):
                    self._in_fence = False
                    self._fence_char = ""
                    self._fence_len = 0
                    is_fence_line = True

        if cfg.preserve_diff_context and not self._in_fence:
            if _DIFF_HUNK_RE.match(line_body):
                self._in_diff_hunk = True
            elif self._in_diff_hunk and line_body and line_body[0] not in (" ", "+", "-", "\\"):
                self._in_diff_hunk = False

        if cfg.preserve_diff_context and self._in_diff_hunk and line_body == " ":
            compacted_line = " "
            is_blank = False
        else:
            protected = cfg.preserve_code_blocks and (self._in_fence or is_fence_line)
            compacted_line = _compact_line(
                line_body,
                preserve_indentation=True if protected else cfg.preserve_indentation,
                collapse_inline_spaces=False if protected else cfg.collapse_inline_spaces,
                strip_trailing_whitespace=cfg.strip_trailing_whitespace,
                preserve_markdown_breaks=False if protected else cfg.preserve_markdown_breaks,
            )
            is_blank = compacted_line.strip(" \t") == ""

        if is_blank:
            if not self._seen_content and cfg.strip_outer_whitespace:
                return ""
            if self._pending_blanks < cfg.max_blank_lines:
                self._pending_blanks += 1
            return ""

        parts: list[str] = []
        if self._pending_blanks:
            parts.append("\n" * self._pending_blanks)
            self._pending_blanks = 0
        parts.append(compacted_line + "\n")
        self._seen_content = True
        self._emitted_any = True
        return self._emit_chunk("".join(parts))

    def finish(self) -> str:
        """Flush any buffered trailing blank lines (if ``strip_outer_whitespace=False``)."""
        if not self.config.strip_outer_whitespace and self._pending_blanks:
            out = "\n" * self._pending_blanks
            self._pending_blanks = 0
            return self._emit_chunk(out)
        self._pending_blanks = 0
        return ""

    def to_result(self) -> CutResult:
        """Build a ``CutResult`` summary (with ``text=""`` since output was streamed)."""
        return CutResult(
            text="",
            original_chars=self.original_chars,
            compacted_chars=self.compacted_chars,
            estimated_tokens_before=self.estimated_tokens_before,
            estimated_tokens_after=self.estimated_tokens_after,
        )
