"""Command-line interface for token_cutter."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import BinaryIO, TextIO

from . import __version__
from .core import CutConfig, Mode, StreamCompactor, cut_with_stats
from .hooks import (
    SUPPORTED_PLATFORMS,
    detect_binary_path,
    handle_hook_payload,
    install_integration,
)
from .plugin import SessionStats, TokenCutterPlugin


def _add_config_arguments(
    parser: argparse.ArgumentParser,
    *,
    default_strip_ansi: bool = False,
) -> None:
    parser.add_argument(
        "-m",
        "--mode",
        choices=[Mode.CODE_SAFE.value, Mode.MARKDOWN.value, Mode.AGGRESSIVE.value],
        default=Mode.CODE_SAFE.value,
        help="Compaction mode preset (default: %(default)s).",
    )
    parser.add_argument(
        "--max-blank-lines",
        type=int,
        default=None,
        help="Maximum consecutive blank lines to keep (overrides mode preset).",
    )
    parser.add_argument(
        "--collapse-inline",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Collapse repeated inline spaces/tabs (overrides mode preset).",
    )
    parser.add_argument(
        "--preserve-indent",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Preserve leading indentation on lines (overrides mode preset).",
    )
    parser.add_argument(
        "--preserve-code-blocks",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Protect Markdown fenced code blocks from aggressive compaction.",
    )
    parser.add_argument(
        "--preserve-markdown-breaks",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Preserve CommonMark two-space hard line breaks ('  \\n') outside code fences.",
    )
    parser.add_argument(
        "--collapse-newlines",
        action="store_true",
        default=False,
        help="Join non-code lines with single spaces for maximum compaction.",
    )
    parser.add_argument(
        "--strip-ansi",
        action=argparse.BooleanOptionalAction,
        default=default_strip_ansi,
        help="Strip ANSI terminal escape sequences (default: %(default)s).",
    )
    parser.add_argument(
        "--dedent",
        action="store_true",
        default=False,
        help="Remove common leading whitespace across all lines.",
    )
    parser.add_argument(
        "--keep-trailing-whitespace",
        action="store_true",
        default=False,
        help="Do not remove trailing horizontal whitespace from lines.",
    )
    parser.add_argument(
        "--keep-outer-whitespace",
        action="store_true",
        default=False,
        help="Do not trim leading and trailing blank lines.",
    )
    parser.add_argument(
        "--no-normalize-unicode",
        action="store_true",
        default=False,
        help="Disable normalizing NBSP/Unicode spaces and zero-width characters.",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        default=False,
        help="Print character and estimated token savings to stderr.",
    )


def _config_from_args(args: argparse.Namespace) -> CutConfig:
    cfg = CutConfig.for_mode(args.mode)
    overrides: dict[str, object] = {
        "strip_ansi": bool(args.strip_ansi),
        "dedent_common_indent": bool(args.dedent),
        "collapse_newlines": bool(args.collapse_newlines),
        "strip_trailing_whitespace": not bool(args.keep_trailing_whitespace),
        "strip_outer_whitespace": not bool(args.keep_outer_whitespace),
        "normalize_unicode_spaces": not bool(args.no_normalize_unicode),
    }
    if args.max_blank_lines is not None:
        overrides["max_blank_lines"] = args.max_blank_lines
    if args.collapse_inline is not None:
        overrides["collapse_inline_spaces"] = args.collapse_inline
    if args.preserve_indent is not None:
        overrides["preserve_indentation"] = args.preserve_indent
    if args.preserve_code_blocks is not None:
        overrides["preserve_code_blocks"] = args.preserve_code_blocks
    if args.preserve_markdown_breaks is not None:
        overrides["preserve_markdown_breaks"] = args.preserve_markdown_breaks
    return replace(cfg, **overrides)  # type: ignore[arg-type]


def _format_stats(stats: SessionStats) -> str:
    return (
        f"[token-cutter] chars: {stats.original_chars} -> {stats.compacted_chars} "
        f"(saved {stats.chars_saved}, {stats.reduction_pct:.1f}%) | "
        f"est. tokens: {stats.estimated_tokens_before} -> {stats.estimated_tokens_after} "
        f"(saved ~{stats.estimated_tokens_saved})"
    )


def _build_main_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="token-cutter",
        description=(
            "Remove redundant whitespace from text, files, LLM chat messages, "
            "or command outputs to save LLM tokens."
        ),
        epilog=(
            "Subcommands:\n"
            "  token-cutter exec [OPTIONS] -- <command...>\n"
            "      Run a command and compact its stdout/stderr before outputting.\n"
            "  token-cutter hook <antigravity|claude-code|cursor|gemini-cli|copilot> [OPTIONS]\n"
            "      Handle a coding-agent hook JSON payload on stdin.\n"
            "  token-cutter init <antigravity|claude-code|cursor|gemini-cli|codex|windsurf|cline|roo-code|opencode|copilot|all> [OPTIONS]\n"
            "      Install automatic plugin/hook/rules configuration for an AI coding agent.\n\n"
            "Examples:\n"
            "  cat prompt.txt | token-cutter --stats\n"
            "  token-cutter -m aggressive notes.txt\n"
            "  token-cutter --in-place src/app.py\n"
            "  token-cutter --json-messages < messages.json\n"
            "  token-cutter exec -- git diff\n"
            "  token-cutter init claude-code --scope global"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        default=False,
        help="Update token-cutter by pulling the latest changes from git.",
    )
    _add_config_arguments(parser, default_strip_ansi=False)
    parser.add_argument(
        "-i",
        "--in-place",
        action="store_true",
        default=False,
        help="Compact files in place instead of printing to stdout.",
    )
    parser.add_argument(
        "--json-messages",
        action="store_true",
        default=False,
        help="Treat input as a JSON array of LLM chat messages (or object with 'messages').",
    )
    parser.add_argument(
        "--tool-only",
        action="store_true",
        default=False,
        help="With --json-messages, compact only tool outputs and leave user/system/assistant messages untouched.",
    )
    parser.add_argument(
        "files",
        nargs="*",
        help="Files to compact (reads from stdin when omitted or '-').",
    )
    return parser


def _build_exec_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="token-cutter exec",
        description="Execute a command and compact its output to save LLM tokens.",
        epilog="Example: token-cutter exec -m code-safe --stats -- pytest -q",
    )
    _add_config_arguments(parser, default_strip_ansi=True)
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command to execute (prefix with '--' if the command has flags).",
    )
    return parser


def _stream_pipe(
    pipe: BinaryIO,
    dest: TextIO,
    cfg: CutConfig,
    stats: SessionStats,
    stats_lock: threading.Lock,
) -> None:
    """Stream bytes from a child pipe through ``StreamCompactor`` in O(1) memory.

    If a NUL byte is encountered (binary output), passes raw bytes through untouched.
    """
    compactor = StreamCompactor(config=cfg)
    binary_mode = False
    raw_dest = getattr(dest, "buffer", None)

    try:
        while True:
            chunk = pipe.readline()
            if not chunk:
                break
            if not binary_mode and b"\x00" in chunk:
                binary_mode = True
                flushed = compactor.finish()
                if flushed:
                    dest.write(flushed)
                    dest.flush()
            if binary_mode:
                if raw_dest is not None:
                    raw_dest.write(chunk)
                    raw_dest.flush()
                else:
                    dest.write(chunk.decode("utf-8", errors="replace"))
                    dest.flush()
                continue

            line = chunk.decode("utf-8", errors="replace")
            out = compactor.feed_line(line)
            if out:
                dest.write(out)
                dest.flush()

        if not binary_mode:
            tail = compactor.finish()
            if tail:
                dest.write(tail)
                dest.flush()
            if compactor.original_chars > 0:
                with stats_lock:
                    stats.record(compactor.to_result())
    finally:
        pipe.close()


def _run_exec(argv: Sequence[str]) -> int:
    parser = _build_exec_parser()
    args = parser.parse_args(argv)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("No command provided. Usage: token-cutter exec [OPTIONS] -- <command...>")

    cfg = _config_from_args(args)
    stats = SessionStats()

    # Full-buffer path only when multi-line global transforms are requested
    needs_full_buffer = cfg.dedent_common_indent or cfg.collapse_newlines

    if needs_full_buffer:
        try:
            proc = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
            )
        except FileNotFoundError:
            sys.stderr.write(f"token-cutter: command not found: {command[0]}\n")
            return 127
        except PermissionError:
            if shutil.which(command[0]) is None and not Path(command[0]).exists():
                sys.stderr.write(f"token-cutter: command not found: {command[0]}\n")
                return 127
            sys.stderr.write(f"token-cutter: permission denied: {command[0]}\n")
            return 126

        if proc.stdout:
            out_res = cut_with_stats(proc.stdout, config=cfg)
            stats.record(out_res)
            if out_res.text:
                sys.stdout.write(out_res.text)
                if not out_res.text.endswith("\n"):
                    sys.stdout.write("\n")

        if proc.stderr:
            err_res = cut_with_stats(proc.stderr, config=cfg)
            stats.record(err_res)
            if err_res.text:
                sys.stderr.write(err_res.text)
                if not err_res.text.endswith("\n"):
                    sys.stderr.write("\n")

        if args.stats:
            sys.stderr.write(_format_stats(stats) + "\n")
        return proc.returncode

    try:
        proc_stream = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        sys.stderr.write(f"token-cutter: command not found: {command[0]}\n")
        return 127
    except PermissionError:
        if shutil.which(command[0]) is None and not Path(command[0]).exists():
            sys.stderr.write(f"token-cutter: command not found: {command[0]}\n")
            return 127
        sys.stderr.write(f"token-cutter: permission denied: {command[0]}\n")
        return 126

    stats_lock = threading.Lock()
    threads: list[threading.Thread] = []
    if proc_stream.stdout is not None:
        t_out = threading.Thread(
            target=_stream_pipe,
            args=(proc_stream.stdout, sys.stdout, cfg, stats, stats_lock),
            daemon=True,
        )
        t_out.start()
        threads.append(t_out)
    if proc_stream.stderr is not None:
        t_err = threading.Thread(
            target=_stream_pipe,
            args=(proc_stream.stderr, sys.stderr, cfg, stats, stats_lock),
            daemon=True,
        )
        t_err.start()
        threads.append(t_err)

    for thread in threads:
        thread.join()
    returncode = proc_stream.wait()

    if args.stats:
        sys.stderr.write(_format_stats(stats) + "\n")

    return returncode


def _compact_json_payload(raw: str, plugin: TokenCutterPlugin) -> str:
    payload = json.loads(raw)
    if isinstance(payload, list):
        compacted = plugin.process_messages(payload)
    elif isinstance(payload, dict) and isinstance(payload.get("messages"), list):
        compacted = dict(payload)
        compacted["messages"] = plugin.process_messages(payload["messages"])
    else:
        raise ValueError(
            "Expected a JSON array of messages or a JSON object containing a 'messages' list."
        )
    return json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))


def _build_hook_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="token-cutter hook",
        description="Process an AI coding agent lifecycle hook payload on stdin.",
    )
    parser.add_argument(
        "platform",
        help="Target agent platform: antigravity, claude-code (claude), cursor, gemini-cli (gemini), or copilot.",
    )
    parser.add_argument(
        "-m",
        "--mode",
        choices=[Mode.CODE_SAFE.value, Mode.MARKDOWN.value, Mode.AGGRESSIVE.value],
        default=Mode.CODE_SAFE.value,
        help="Compaction mode for wrapped commands/outputs (default: %(default)s).",
    )
    parser.add_argument(
        "--binary",
        default=None,
        help="Executable path used when wrapping shell commands (defaults to detected binary).",
    )
    parser.add_argument(
        "--decision",
        choices=["allow", "ask"],
        default="allow",
        help="Antigravity PreToolUse decision when rewriting safe commands (default: %(default)s).",
    )
    parser.add_argument(
        "--shell",
        default=None,
        help="Shell executable for `-c` wrapping (defaults to detected bash/zsh/sh).",
    )
    parser.add_argument(
        "--skip-proxies",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Skip wrapping commands already prefixed with external token proxies like `rtk` (default: True).",
    )
    return parser


def _run_hook(argv: Sequence[str]) -> int:
    parser = _build_hook_parser()
    args = parser.parse_args(argv)
    raw = sys.stdin.read().strip()
    if not raw:
        sys.stdout.write("{}\n")
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        # Fail open on malformed hook input so agent tool calls are not broken
        sys.stdout.write("{}\n")
        return 0

    if not isinstance(payload, dict):
        sys.stdout.write("{}\n")
        return 0

    binary = args.binary or detect_binary_path()
    try:
        response = handle_hook_payload(
            args.platform,
            payload,
            mode=args.mode,
            binary=binary,
            decision=args.decision,
            shell=args.shell,
            skip_proxies=args.skip_proxies,
        )
    except ValueError as exc:
        sys.stderr.write(f"token-cutter: {exc}\n")
        return 2

    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
    return 0


def _build_init_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="token-cutter init",
        description="Install automatic token-cutter plugin/hook config for AI coding agents.",
    )
    parser.add_argument(
        "platform",
        help=(
            "Target platform: antigravity, claude-code (claude), cursor, gemini-cli (gemini), "
            "codex, windsurf, cline, roo-code (roo), opencode, copilot, or all."
        ),
    )
    parser.add_argument(
        "--scope",
        choices=["project", "global"],
        default=None,
        help=(
            "Install into the current project directory or user global config "
            "(defaults to 'global' for antigravity, 'project' for other platforms)."
        ),
    )
    parser.add_argument(
        "-m",
        "--mode",
        choices=[Mode.CODE_SAFE.value, Mode.MARKDOWN.value, Mode.AGGRESSIVE.value],
        default=Mode.CODE_SAFE.value,
        help="Default compaction mode configured in the hook/plugin (default: %(default)s).",
    )
    parser.add_argument(
        "--binary",
        default=None,
        help="Explicit path to token-cutter executable to embed in hook commands.",
    )
    parser.add_argument(
        "--skip-proxies",
        action="store_true",
        default=False,
        help="Configure hooks to skip commands already prefixed with external proxies like `rtk`.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print target file paths without writing to disk.",
    )
    return parser


def _run_init(argv: Sequence[str]) -> int:
    parser = _build_init_parser()
    args = parser.parse_args(argv)
    targets = (
        list(SUPPORTED_PLATFORMS)
        if args.platform.strip().lower() == "all"
        else [args.platform]
    )

    written_all: list[Path] = []
    for target in targets:
        effective_scope = args.scope or (
            "global" if target.strip().lower() in ("antigravity", "agy") else "project"
        )
        try:
            paths = install_integration(
                target,
                scope=effective_scope,
                mode=args.mode,
                binary=args.binary,
                skip_proxies=args.skip_proxies,
                dry_run=args.dry_run,
            )
        except ValueError as exc:
            sys.stderr.write(f"token-cutter: {exc}\n")
            return 2
        written_all.extend(paths)
        if (
            target.strip().lower() in ("antigravity", "agy")
            and effective_scope == "project"
        ):
            sys.stderr.write(
                "token-cutter: note: Antigravity only executes plugin hooks.json from global "
                "plugins (~/.gemini/config/plugins/); use --scope global for automatic hooks.\n"
            )

    verb = "Would write" if args.dry_run else "Installed"
    for path in written_all:
        sys.stdout.write(f"{verb}: {path}\n")
    return 0


def _find_git_repo_root(start: Path | None = None) -> Path | None:
    """Walk upward from the package directory to locate the git repository root."""
    current = (start or Path(__file__).resolve().parent).resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _run_update(repo_root: Path | None = None) -> int:
    """Pull the latest changes for token-cutter from its git repository."""
    root = repo_root if repo_root is not None else _find_git_repo_root()
    if root is None:
        sys.stderr.write(
            "token-cutter: cannot auto-update because no git repository was found. "
            "Reinstall from git with: pip install -e .\n"
        )
        return 1

    git_bin = shutil.which("git")
    if git_bin is None:
        sys.stderr.write("token-cutter: git is not installed or not on PATH.\n")
        return 1

    proc = subprocess.run(
        [git_bin, "-C", str(root), "pull", "--ff-only"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    if proc.stdout:
        sys.stdout.write(proc.stdout)
        if not proc.stdout.endswith("\n"):
            sys.stdout.write("\n")
    if proc.stderr:
        sys.stderr.write(proc.stderr)
        if not proc.stderr.endswith("\n"):
            sys.stderr.write("\n")
    return proc.returncode


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``token-cutter`` CLI."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "exec":
        return _run_exec(raw_argv[1:])
    if raw_argv and raw_argv[0] == "hook":
        return _run_hook(raw_argv[1:])
    if raw_argv and raw_argv[0] == "init":
        return _run_init(raw_argv[1:])
    if raw_argv and raw_argv[0] == "update":
        return _run_update()

    parser = _build_main_parser()
    args = parser.parse_args(raw_argv)

    if args.update:
        return _run_update()

    try:
        cfg = _config_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))

    compact_non_tool = not bool(args.tool_only)
    plugin = TokenCutterPlugin(
        config=cfg,
        tool_output_config=cfg,
        compact_user_messages=compact_non_tool,
        compact_system_messages=compact_non_tool,
        compact_assistant_messages=compact_non_tool,
    )

    if args.in_place and (not args.files or args.files == ["-"]):
        parser.error("--in-place requires one or more file paths.")

    if args.json_messages:
        sources = args.files or ["-"]
        outputs: list[str] = []
        for src in sources:
            if src != "-" and not Path(src).is_file():
                sys.stderr.write(f"token-cutter: file not found: {src}\n")
                return 1
            raw = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8")
            try:
                compacted_json = _compact_json_payload(raw, plugin)
            except (json.JSONDecodeError, ValueError) as exc:
                sys.stderr.write(f"token-cutter: error processing {src}: {exc}\n")
                return 2
            if args.in_place and src != "-":
                Path(src).write_text(compacted_json + "\n", encoding="utf-8")
            else:
                outputs.append(compacted_json)
        if outputs:
            sys.stdout.write("\n".join(outputs) + "\n")
        if args.stats:
            sys.stderr.write(_format_stats(plugin.stats) + "\n")
        return 0

    if not args.files or args.files == ["-"]:
        raw_text = sys.stdin.read()
        result = cut_with_stats(raw_text, config=cfg)
        plugin.stats.record(result)
        sys.stdout.write(result.text)
        if result.text and raw_text.endswith("\n") and not result.text.endswith("\n"):
            sys.stdout.write("\n")
        if args.stats:
            sys.stderr.write(_format_stats(plugin.stats) + "\n")
        return 0

    rendered_parts: list[str] = []
    for file_arg in args.files:
        if file_arg == "-":
            raw_text = sys.stdin.read()
            result = cut_with_stats(raw_text, config=cfg)
            plugin.stats.record(result)
            rendered_parts.append(result.text)
            continue

        file_path = Path(file_arg)
        if not file_path.is_file():
            sys.stderr.write(f"token-cutter: file not found: {file_arg}\n")
            return 1

        result = plugin.process_file(file_path, in_place=args.in_place)
        if not args.in_place:
            rendered_parts.append(result.text)

    if rendered_parts:
        joined = "\n".join(rendered_parts)
        sys.stdout.write(joined)
        if joined and not joined.endswith("\n"):
            sys.stdout.write("\n")

    if args.stats:
        sys.stderr.write(_format_stats(plugin.stats) + "\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
