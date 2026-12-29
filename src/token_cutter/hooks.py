"""Agent hook handlers and installers for Antigravity, Claude Code, Cursor, Gemini CLI, Codex, Windsurf, Cline, Roo Code, OpenCode, and Copilot."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Any

from . import __version__
from .core import CutConfig, Mode
from .plugin import TokenCutterPlugin

SUPPORTED_PLATFORMS = (
    "antigravity",
    "claude-code",
    "cursor",
    "gemini-cli",
    "codex",
    "windsurf",
    "cline",
    "roo-code",
    "opencode",
    "copilot",
)
PLATFORM_ALIASES: dict[str, str] = {
    "antigravity": "antigravity",
    "agy": "antigravity",
    "claude-code": "claude-code",
    "claude": "claude-code",
    "cursor": "cursor",
    "gemini-cli": "gemini-cli",
    "gemini": "gemini-cli",
    "codex": "codex",
    "openai-codex": "codex",
    "windsurf": "windsurf",
    "cline": "cline",
    "roo-code": "roo-code",
    "roo": "roo-code",
    "opencode": "opencode",
    "copilot": "copilot",
    "github-copilot": "copilot",
}

# External CLI token-reduction proxies (e.g. rtk-ai/rtk) that can be skipped via --skip-proxies
_EXTERNAL_PROXY_BINARIES = frozenset({"rtk"})

_SECTION_START = "<!-- token-cutter:start -->"
_SECTION_END = "<!-- token-cutter:end -->"

# Interactive or streaming commands that should never be buffered by `token-cutter exec`
_INTERACTIVE_BINARIES = frozenset(
    {
        "vim",
        "vi",
        "nvim",
        "nano",
        "emacs",
        "less",
        "more",
        "man",
        "top",
        "htop",
        "btop",
        "ssh",
        "mosh",
        "tmux",
        "screen",
        "watch",
        "irb",
        "pry",
        "psql",
        "mysql",
        "sqlite3",
        "mongosh",
        "redis-cli",
        "ftp",
        "sftp",
        "telnet",
    }
)

# Tools whose output should not be whitespace-mutated (exact-match edits rely on original text)
_FILE_READ_TOOLS = frozenset(
    {
        "read",
        "read_file",
        "view_file",
        "view_file_outline",
        "view_code_item",
        "edit",
        "edit_file",
        "write",
        "write_file",
    }
)

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_TRAILING_BG_RE = re.compile(r"(?<!&)&(?!&)\s*$")

# Streaming log-following commands that never exit on their own
_STREAMING_FOLLOW_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:tail|journalctl|stern|docker(?:\s+compose)?\s+logs|kubectl\s+logs)\b"
    r"[^\n;&|]*(?:\s-[A-Za-z]*f|\s--follow)\b"
)

# Foreground dev servers and file watchers that block indefinitely
_LONG_RUNNING_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:dev|start|serve|watch)\b"
    r"|vite(?:\s|$)"
    r"|next\s+dev\b"
    r"|nuxt\s+dev\b"
    r"|uvicorn\b"
    r"|gunicorn\b"
    r"|flask\s+run\b"
    r"|[^\n;&|]*manage\.py\s+runserver\b"
    r"|rails\s+(?:s|server)\b"
    r"|cargo\s+watch\b"
    r"|nodemon\b"
    r"|(?:tsc|webpack|jest|vitest|pytest-watch|ptw)\b[^\n;&|]*(?:\s--watch\b|\s-w\b)"
    r")"
)

# Privileged, destructive, or exact-patch commands that should never be rewritten/auto-allowed
_RISKY_BINARIES = frozenset(
    {
        "sudo",
        "su",
        "doas",
        "rm",
        "rmdir",
        "dd",
        "mkfs",
        "fdisk",
        "diskutil",
        "chmod",
        "chown",
        "kill",
        "pkill",
        "killall",
        "reboot",
        "shutdown",
        "halt",
        "patch",
    }
)

_RISKY_PATTERNS_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"git\s+(?:push|reset|clean|rebase|format-patch|apply|am)\b"
    r"|docker\s+(?:rm|rmi|system\s+prune|volume\s+rm)\b"
    r"|kubectl\s+(?:delete|apply|patch|replace|drain)\b"
    r"|terraform\s+(?:apply|destroy)\b"
    r")|\|\s*(?:sh|bash|zsh|dash)\b"
)

_BARE_REPLS = frozenset(
    {"python", "python3", "node", "bash", "zsh", "sh", "fish", "ruby", "lua"}
)

_POSIX_SHELL_NAMES = frozenset({"bash", "zsh", "sh", "dash", "ksh"})


def detect_shell() -> str:
    """Return a shell executable suitable for ``-c`` wrapping (prefers bash/zsh over bare sh)."""
    env_shell = os.environ.get("SHELL", "").strip()
    if env_shell:
        shell_path = Path(env_shell)
        if shell_path.name in _POSIX_SHELL_NAMES and shell_path.is_file():
            return str(shell_path)
    for candidate in ("bash", "zsh", "sh"):
        found = shutil.which(candidate)
        if found:
            return found
    return "sh"


def _extract_command_tokens(command: str) -> list[str]:
    """Return tokens starting at the actual executable (skipping VAR=val and `env`)."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()

    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        if Path(tok).name == "env":
            idx += 1
            # Skip simple env flags like `-i`, `-u VAR`
            while idx < len(tokens) and tokens[idx].startswith("-"):
                flag = tokens[idx]
                idx += 1
                if flag in ("-u", "-C", "-S") and idx < len(tokens):
                    idx += 1
            continue
        break
    return tokens[idx:]


def normalize_platform(name: str) -> str:
    """Resolve platform aliases to a canonical platform name."""
    key = name.strip().lower().replace("_", "-")
    if key in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[key]
    valid = ", ".join(SUPPORTED_PLATFORMS)
    raise ValueError(f"Unsupported platform {name!r}. Expected one of: {valid}")


def _env_skip_proxies() -> bool:
    if os.environ.get("TOKEN_CUTTER_WRAP_PROXIES", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return False
    val = os.environ.get("TOKEN_CUTTER_SKIP_PROXIES", "").strip().lower()
    if val in {"0", "false", "no", "off"}:
        return False
    return True


def should_wrap_command(command: str, *, skip_proxies: bool | None = None) -> bool:
    """Return True if ``command`` is safe to wrap with ``token-cutter exec``.

    Skips commands with leading whitespace (which suppresses shell history
    recording under ``HISTCONTROL=ignorespace`` / ``HIST_IGNORE_SPACE``) and,
    by default (``skip_proxies=True``), commands already prefixed with external
    CLI token proxies such as ``rtk``.
    """
    if not command or command[0] in (" ", "\t"):
        return False

    stripped = command.strip()
    if not stripped:
        return False

    # Avoid double-wrapping or recursive hook invocations
    if "token-cutter" in stripped or "token_cutter" in stripped:
        return False

    effective_skip_proxies = _env_skip_proxies() if skip_proxies is None else skip_proxies

    # Skip backgrounded, streaming, long-running dev servers, or risky/patch commands
    if (
        _TRAILING_BG_RE.search(stripped)
        or _STREAMING_FOLLOW_RE.search(stripped)
        or _LONG_RUNNING_RE.search(stripped)
        or _RISKY_PATTERNS_RE.search(stripped)
    ):
        return False

    # Inspect every command segment separated by &&, ||, ;, or |
    segments = re.split(r"\s*(?:&&|\|\||[;|])\s*", stripped)
    first_segment_tokens: list[str] | None = None
    for segment in segments:
        seg = segment.strip()
        if not seg:
            continue
        cmd_tokens = _extract_command_tokens(seg)
        if not cmd_tokens:
            continue
        if first_segment_tokens is None:
            first_segment_tokens = cmd_tokens
        binary_name = Path(cmd_tokens[0]).name.lower()
        if binary_name in _INTERACTIVE_BINARIES or binary_name in _RISKY_BINARIES:
            return False
        if effective_skip_proxies and binary_name in _EXTERNAL_PROXY_BINARIES:
            return False

    if not first_segment_tokens:
        return False

    # Skip bare interactive language REPLs (e.g. `python3`, `FOO=1 python3`, `env node`)
    first_cmd = Path(first_segment_tokens[0]).name.lower()
    if first_cmd in _BARE_REPLS and len(first_segment_tokens) == 1:
        return False

    return True


def wrap_shell_command(
    command: str,
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    shell: str | None = None,
) -> str:
    """Wrap a shell command so its stdout/stderr are compacted via ``token-cutter exec``."""
    resolved_mode = Mode.coerce(mode).value
    resolved_shell = shell or detect_shell()
    return (
        f"{shlex.quote(binary)} exec -m {resolved_mode} -- "
        f"{shlex.quote(resolved_shell)} -c {shlex.quote(command)}"
    )


def handle_antigravity_hook(
    payload: Mapping[str, Any],
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    decision: str = "allow",
    shell: str | None = None,
    skip_proxies: bool | None = None,
) -> dict[str, Any]:
    """Handle an Antigravity ``PreToolUse`` hook payload for ``run_command``."""
    event = str(payload.get("hookEventName", "PreToolUse"))
    if event != "PreToolUse":
        return {}

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, Mapping):
        return {}

    if str(tool_call.get("name", "")) != "run_command":
        return {}

    args = tool_call.get("args")
    if not isinstance(args, Mapping):
        return {}

    if args.get("IsDaemon"):
        return {}

    command = args.get("CommandLine")
    if not isinstance(command, str) or not should_wrap_command(
        command, skip_proxies=skip_proxies
    ):
        return {}

    return {
        "decision": decision,
        "overwrite": {
            "CommandLine": wrap_shell_command(
                command, mode=mode, binary=binary, shell=shell
            ),
        },
    }


def handle_claude_code_hook(
    payload: Mapping[str, Any],
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    shell: str | None = None,
    skip_proxies: bool | None = None,
) -> dict[str, Any]:
    """Handle Claude Code ``PreToolUse`` (Bash) and ``PostToolUse`` hook payloads."""
    event = str(payload.get("hook_event_name", ""))
    tool_name = str(payload.get("tool_name", ""))

    if event == "PreToolUse" or (not event and "tool_input" in payload and "tool_response" not in payload):
        if tool_name and tool_name.lower() != "bash":
            return {}
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, Mapping):
            return {}
        if tool_input.get("run_in_background"):
            return {}
        command = tool_input.get("command")
        if not isinstance(command, str) or not should_wrap_command(
            command, skip_proxies=skip_proxies
        ):
            return {}

        updated_input = dict(tool_input)
        updated_input["command"] = wrap_shell_command(
            command, mode=mode, binary=binary, shell=shell
        )
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "updatedInput": updated_input,
            }
        }

    if event == "PostToolUse" or "tool_response" in payload:
        if tool_name.lower() in _FILE_READ_TOOLS:
            return {}
        response = payload.get("tool_response")
        if response is None:
            return {}
        plugin = TokenCutterPlugin(
            tool_output_config=CutConfig.for_tool_output(mode),
        )
        compacted = plugin.process_tool_output(response)
        if compacted == response:
            return {}
        return {"updatedToolOutput": compacted}

    return {}


def handle_copilot_hook(
    payload: Mapping[str, Any],
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    shell: str | None = None,
    skip_proxies: bool | None = None,
) -> dict[str, Any]:
    """Handle GitHub Copilot ``preToolUse`` / ``postToolUse`` hook payloads."""
    tool_name = str(payload.get("toolName") or payload.get("tool_name") or "").lower()
    raw_args = payload.get("toolArgs") or payload.get("tool_args")

    if isinstance(raw_args, str):
        try:
            args: Any = json.loads(raw_args)
        except json.JSONDecodeError:
            args = {}
    elif isinstance(raw_args, Mapping):
        args = dict(raw_args)
    else:
        args = {}

    if tool_name in {"bash", "shell", "run_in_terminal", "terminal", "run_command"}:
        cmd = args.get("command") or args.get("CommandLine")
        if isinstance(cmd, str) and should_wrap_command(cmd, skip_proxies=skip_proxies):
            key = "command" if "command" in args else "CommandLine"
            updated_args = dict(args)
            updated_args[key] = wrap_shell_command(
                cmd, mode=mode, binary=binary, shell=shell
            )
            return {
                "updatedArgs": updated_args,
            }

    return {}


def handle_cursor_hook(
    payload: Mapping[str, Any],
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    shell: str | None = None,
    skip_proxies: bool | None = None,
) -> dict[str, Any]:
    """Handle Cursor ``beforeShellExecution`` and ``preToolUse`` hook payloads."""
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, Mapping):
        tool_name = str(payload.get("tool_name", "")).lower()
        if tool_name and tool_name not in {"shell", "bash", "run_terminal_cmd", "terminal"}:
            return {}
        command = tool_input.get("command")
        if not isinstance(command, str) or not should_wrap_command(
            command, skip_proxies=skip_proxies
        ):
            return {}
        updated_input = dict(tool_input)
        updated_input["command"] = wrap_shell_command(
            command, mode=mode, binary=binary, shell=shell
        )
        return {
            "permission": "allow",
            "updated_input": updated_input,
        }

    command = payload.get("command")
    if not isinstance(command, str) or not should_wrap_command(
        command, skip_proxies=skip_proxies
    ):
        return {}

    return {
        "permission": "allow",
        "updated_input": {
            "command": wrap_shell_command(command, mode=mode, binary=binary, shell=shell)
        },
    }


def handle_gemini_cli_hook(
    payload: Mapping[str, Any],
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    shell: str | None = None,
    skip_proxies: bool | None = None,
) -> dict[str, Any]:
    """Handle Gemini CLI ``BeforeTool`` hook payloads for ``run_shell_command``."""
    event = str(payload.get("hook_event_name", "BeforeTool"))
    if event and event != "BeforeTool":
        return {}

    tool_name = str(payload.get("tool_name", ""))
    if tool_name and tool_name != "run_shell_command":
        return {}

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, Mapping):
        return {}

    command = tool_input.get("command")
    if not isinstance(command, str) or not should_wrap_command(
        command, skip_proxies=skip_proxies
    ):
        return {}

    updated_input = dict(tool_input)
    updated_input["command"] = wrap_shell_command(
        command, mode=mode, binary=binary, shell=shell
    )
    return {
        "hookSpecificOutput": {
            "tool_input": updated_input,
        }
    }


def handle_hook_payload(
    platform: str,
    payload: Mapping[str, Any],
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    decision: str = "allow",
    shell: str | None = None,
    skip_proxies: bool | None = None,
) -> dict[str, Any]:
    """Dispatch a hook JSON payload to the requested platform adapter."""
    resolved = normalize_platform(platform)
    if resolved == "antigravity":
        return handle_antigravity_hook(
            payload,
            mode=mode,
            binary=binary,
            decision=decision,
            shell=shell,
            skip_proxies=skip_proxies,
        )
    if resolved == "claude-code":
        return handle_claude_code_hook(
            payload, mode=mode, binary=binary, shell=shell, skip_proxies=skip_proxies
        )
    if resolved == "copilot":
        return handle_copilot_hook(
            payload, mode=mode, binary=binary, shell=shell, skip_proxies=skip_proxies
        )
    if resolved == "cursor":
        return handle_cursor_hook(
            payload, mode=mode, binary=binary, shell=shell, skip_proxies=skip_proxies
        )
    if resolved == "gemini-cli":
        return handle_gemini_cli_hook(
            payload, mode=mode, binary=binary, shell=shell, skip_proxies=skip_proxies
        )
    raise ValueError(
        f"Platform {resolved!r} uses a rules/plugin file rather than a stdin/stdout hook. "
        f"Install it with: token-cutter init {resolved}"
    )


def detect_binary_path() -> str:
    """Resolve the best executable command for hook configs (prefers current venv binary)."""
    venv_bin = Path(sys.executable).parent / "token-cutter"
    if venv_bin.is_file():
        return str(venv_bin)
    found = shutil.which("token-cutter")
    if found:
        return found
    return "token-cutter"


def render_antigravity_plugin_json() -> dict[str, Any]:
    return {
        "name": "token-cutter",
        "displayName": "Token Cutter",
        "description": (
            "Automatically trims redundant whitespace and ANSI codes from shell command "
            "outputs so LLMs do not burn extra tokens."
        ),
        "version": __version__,
        "author": "Aram",
        "repository": "https://github.com/aram2726/token_cutter",
        "suggestedPrompts": [
            "Run tests with compacted output via token-cutter",
            "Compact whitespace in this file using token-cutter",
            "Check token savings on my git diff with token-cutter",
        ],
    }


def _hook_cmd(
    platform: str,
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    skip_proxies: bool = False,
) -> str:
    resolved_mode = Mode.coerce(mode).value
    parts = [
        shlex.quote(binary),
        "hook",
        platform,
        "-m",
        resolved_mode,
        "--binary",
        shlex.quote(binary),
    ]
    if skip_proxies:
        parts.append("--skip-proxies")
    return " ".join(parts)


def render_antigravity_hooks_json(
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    skip_proxies: bool = False,
) -> dict[str, Any]:
    cmd = _hook_cmd("antigravity", mode=mode, binary=binary, skip_proxies=skip_proxies)
    return {
        "token-cutter": {
            "PreToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": cmd,
                            "timeout": 10,
                        }
                    ],
                }
            ]
        }
    }


def render_claude_plugin_json() -> dict[str, Any]:
    return {
        "name": "token-cutter",
        "version": __version__,
        "description": (
            "Automatically trims redundant whitespace and ANSI codes from Bash and tool "
            "outputs to reduce LLM token usage."
        ),
        "author": {"name": "Aram"},
        "repository": "https://github.com/aram2726/token_cutter",
    }


def render_claude_hooks_json(
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    skip_proxies: bool = False,
) -> dict[str, Any]:
    cmd = _hook_cmd("claude-code", mode=mode, binary=binary, skip_proxies=skip_proxies)
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": cmd,
                            "timeout": 10,
                        }
                    ],
                }
            ]
        }
    }


def render_copilot_hooks_json(
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    skip_proxies: bool = False,
) -> dict[str, Any]:
    cmd = _hook_cmd("copilot", mode=mode, binary=binary, skip_proxies=skip_proxies)
    return {
        "version": 1,
        "hooks": {
            "preToolUse": [
                {
                    "type": "command",
                    "command": cmd,
                    "timeoutSec": 10,
                }
            ]
        },
    }


def render_cursor_hooks_json(
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    skip_proxies: bool = False,
) -> dict[str, Any]:
    cmd = _hook_cmd("cursor", mode=mode, binary=binary, skip_proxies=skip_proxies)
    return {
        "version": 1,
        "hooks": {
            "beforeShellExecution": [
                {
                    "command": cmd,
                    "timeout": 10,
                }
            ]
        },
    }


def render_gemini_cli_hooks_json(
    *,
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str = "token-cutter",
    skip_proxies: bool = False,
) -> dict[str, Any]:
    cmd = _hook_cmd("gemini-cli", mode=mode, binary=binary, skip_proxies=skip_proxies)
    return {
        "hooks": {
            "BeforeTool": [
                {
                    "matcher": "run_shell_command",
                    "hooks": [
                        {
                            "name": "token-cutter",
                            "type": "command",
                            "command": cmd,
                            "timeout": 10000,
                        }
                    ],
                }
            ]
        }
    }


def render_agent_instructions_md(*, mode: Mode | str = Mode.CODE_SAFE) -> str:
    resolved_mode = Mode.coerce(mode).value
    return (
        "# Token Cutter Instructions\n\n"
        "When running verbose shell commands (such as test suites, diffs, or logs), "
        f"wrap them with `token-cutter exec -m {resolved_mode} -- <command>` so redundant "
        "whitespace and ANSI escape codes are stripped before entering context.\n"
        "If another CLI token proxy (such as `rtk`) is installed, `token-cutter` composes "
        "cleanly with it (e.g. `token-cutter exec -- rtk git diff`).\n"
    )


def render_cursor_rule_mdc(*, mode: Mode | str = Mode.CODE_SAFE) -> str:
    body = render_agent_instructions_md(mode=mode)
    return (
        "---\n"
        "description: Strip redundant whitespace and ANSI codes from verbose command output with token-cutter\n"
        "alwaysApply: true\n"
        "---\n\n"
        f"{body}"
    )


def render_copilot_instructions_md(*, mode: Mode | str = Mode.CODE_SAFE) -> str:
    return render_agent_instructions_md(mode=mode)


def render_opencode_plugin_ts(*, mode: Mode | str = Mode.CODE_SAFE) -> str:
    resolved_mode = Mode.coerce(mode).value
    return f"""// Auto-generated by token-cutter v{__version__}
// OpenCode v2 plugin: compacts redundant whitespace and ANSI codes in tool outputs.
// User/system messages are untouched by default (set TOKEN_CUTTER_COMPACT_USER_INPUT=1 to opt in).
// Override mode via env var: TOKEN_CUTTER_MODE=code-safe | markdown | aggressive

const ANSI_RE = /\\x1b(?:\\[[0-?]*[ -/]*[@-~]|\\][^\\x07\\x1b]*(?:\\x07|\\x1b\\\\)|[@-Z\\\\-_])/g;
const UNICODE_SPACES_RE = /[\\u00a0\\u1680\\u2000-\\u200a\\u202f\\u205f\\u3000]/g;
const ZERO_WIDTH_RE = /[\\u200b\\u200c\\u200d\\u2060\\ufeff]/g;
const TRAILING_WS_RE = /[ \\t]+$/g;
const INLINE_WS_RE = /[ \\t]{{2,}}/g;
const FENCE_RE = /^([ \\t]*)(`{{3,}}|~{{3,}})(.*)$/;
const DIFF_HUNK_RE = /^@@ -\\d+(?:,\\d+)? \\+\\d+(?:,\\d+)? @@/;
const FILE_READ_TOOLS = new Set(["read", "read_file", "view_file", "edit", "write"]);
const TRUTHY = new Set(["1", "true", "yes", "on"]);

export function cutWhitespace(text: string, mode: string, stripAnsi: boolean): string {{
  if (!text) return text;
  let s = text.replace(/\\r\\n?/g, "\\n");
  if (stripAnsi) s = s.replace(ANSI_RE, "");
  s = s.replace(ZERO_WIDTH_RE, "").replace(UNICODE_SPACES_RE, " ");

  const aggressive = mode === "aggressive";
  const preserveMarkdownBreaks = mode === "markdown";
  const maxBlank = aggressive ? 0 : 1;
  const out: string[] = [];
  let blankCount = 0;
  let inFence = false;
  let fenceChar = "";
  let fenceLen = 0;
  let inDiffHunk = false;

  for (const raw of s.split("\\n")) {{
    let isFenceLine = false;
    if (!aggressive) {{
      const fenceMatch = FENCE_RE.exec(raw);
      if (fenceMatch) {{
        const marker = fenceMatch[2];
        const info = fenceMatch[3].trim();
        if (!inFence) {{
          inFence = true;
          fenceChar = marker[0];
          fenceLen = marker.length;
          isFenceLine = true;
        }} else if (marker[0] === fenceChar && marker.length >= fenceLen && info === "") {{
          inFence = false;
          fenceChar = "";
          fenceLen = 0;
          isFenceLine = true;
        }}
      }}
      if (!inFence) {{
        if (DIFF_HUNK_RE.test(raw)) {{
          inDiffHunk = true;
        }} else if (inDiffHunk && raw && ![" ", "+", "-", "\\\\"].includes(raw[0])) {{
          inDiffHunk = false;
        }}
        if (inDiffHunk && raw === " ") {{
          blankCount = 0;
          out.push(" ");
          continue;
        }}
      }}
    }}

    const inProtectedCode = !aggressive && (inFence || isFenceLine);
    const hasMdHardBreak =
      preserveMarkdownBreaks && !inProtectedCode && raw.trim() !== "" && raw.endsWith("  ");

    let line = raw.replace(TRAILING_WS_RE, "");
    if (aggressive) {{
      line = line.replace(/^[ \\t]+/, "").replace(INLINE_WS_RE, " ");
    }}
    if (hasMdHardBreak) {{
      line += "  ";
    }}
    if (line.trim() === "") {{
      blankCount += 1;
      if (blankCount <= maxBlank) out.push("");
    }} else {{
      blankCount = 0;
      out.push(line);
    }}
  }}

  while (out.length > 0 && out[0] === "") out.shift();
  while (out.length > 0 && out[out.length - 1] === "") out.pop();
  return out.join("\\n");
}}

export default {{
  id: "token-cutter",
  async setup(ctx: any) {{
    const mode = (process.env.TOKEN_CUTTER_MODE || "{resolved_mode}").toLowerCase();
    const compactUserInput = TRUTHY.has(
      (process.env.TOKEN_CUTTER_COMPACT_USER_INPUT || "").trim().toLowerCase()
    );

    if (ctx?.tool?.hook) {{
      await ctx.tool.hook("execute.after", async (event: any) => {{
        const toolName = String(event?.tool || "").toLowerCase();
        if (FILE_READ_TOOLS.has(toolName)) return;
        const res = event?.result;
        if (!res || typeof res !== "object") return;

        if (typeof res.output === "string") {{
          res.output = cutWhitespace(res.output, mode, true);
        }} else if (res.output && typeof res.output === "object" && typeof res.output.output === "string") {{
          res.output.output = cutWhitespace(res.output.output, mode, true);
        }}

        if (Array.isArray(res.content)) {{
          for (const block of res.content) {{
            if (block?.type === "text" && typeof block.text === "string") {{
              block.text = cutWhitespace(block.text, mode, true);
            }}
          }}
        }}
      }});
    }}

    if (ctx?.session?.hook) {{
      await ctx.session.hook("context", async (event: any) => {{
        if (!Array.isArray(event?.messages)) return;
        for (const msg of event.messages) {{
          if (!Array.isArray(msg?.content)) continue;
          const role = String(msg?.role || "").toLowerCase();
          const allowTextCompaction = role === "tool" || compactUserInput;
          for (const part of msg.content) {{
            if (!part || typeof part !== "object") continue;
            if (part.type === "text" && typeof part.text === "string") {{
              if (allowTextCompaction) {{
                part.text = cutWhitespace(part.text, mode, role === "tool");
              }}
            }} else if (part.type === "tool-result") {{
              const toolName = String(part.name || "").toLowerCase();
              if (FILE_READ_TOOLS.has(toolName)) continue;
              if (part.result?.type === "text" && typeof part.result.value === "string") {{
                part.result.value = cutWhitespace(part.result.value, mode, true);
              }}
            }}
          }}
        }}
      }});
    }}
  }},
}};
"""


def _write_json(path: Path, data: Mapping[str, Any], *, dry_run: bool) -> None:
    if dry_run:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _write_text(path: Path, content: str, *, dry_run: bool) -> None:
    if dry_run:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _merge_claude_settings(
    settings_path: Path,
    *,
    mode: Mode | str,
    binary: str,
    skip_proxies: bool,
    dry_run: bool,
) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if settings_path.is_file():
        loaded = json.loads(settings_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded

    hooks_section = existing.setdefault("hooks", {})
    if not isinstance(hooks_section, dict):
        hooks_section = {}
        existing["hooks"] = hooks_section

    pre_list = hooks_section.setdefault("PreToolUse", [])
    if not isinstance(pre_list, list):
        pre_list = []
        hooks_section["PreToolUse"] = pre_list

    desired_entry = render_claude_hooks_json(
        mode=mode, binary=binary, skip_proxies=skip_proxies
    )["hooks"]["PreToolUse"][0]

    # Replace any previous token-cutter Bash hook entry to stay idempotent
    filtered = [
        entry
        for entry in pre_list
        if not (
            isinstance(entry, dict)
            and any(
                isinstance(h, dict) and "token-cutter" in str(h.get("command", ""))
                for h in entry.get("hooks", [])
            )
        )
    ]
    filtered.append(desired_entry)
    hooks_section["PreToolUse"] = filtered

    _write_json(settings_path, existing, dry_run=dry_run)
    return existing


def _merge_cursor_hooks(
    hooks_path: Path,
    *,
    mode: Mode | str,
    binary: str,
    skip_proxies: bool,
    dry_run: bool,
) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if hooks_path.is_file():
        loaded = json.loads(hooks_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded

    existing.setdefault("version", 1)
    hooks_section = existing.setdefault("hooks", {})
    if not isinstance(hooks_section, dict):
        hooks_section = {}
        existing["hooks"] = hooks_section

    before_list = hooks_section.setdefault("beforeShellExecution", [])
    if not isinstance(before_list, list):
        before_list = []
        hooks_section["beforeShellExecution"] = before_list

    desired_entry = render_cursor_hooks_json(
        mode=mode, binary=binary, skip_proxies=skip_proxies
    )["hooks"]["beforeShellExecution"][0]

    filtered = [
        entry
        for entry in before_list
        if not (
            isinstance(entry, dict)
            and "token-cutter" in str(entry.get("command", ""))
        )
    ]
    filtered.append(desired_entry)
    hooks_section["beforeShellExecution"] = filtered

    _write_json(hooks_path, existing, dry_run=dry_run)
    return existing


def _merge_gemini_cli_settings(
    settings_path: Path,
    *,
    mode: Mode | str,
    binary: str,
    skip_proxies: bool,
    dry_run: bool,
) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if settings_path.is_file():
        loaded = json.loads(settings_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded

    hooks_section = existing.setdefault("hooks", {})
    if not isinstance(hooks_section, dict):
        hooks_section = {}
        existing["hooks"] = hooks_section

    before_list = hooks_section.setdefault("BeforeTool", [])
    if not isinstance(before_list, list):
        before_list = []
        hooks_section["BeforeTool"] = before_list

    desired_entry = render_gemini_cli_hooks_json(
        mode=mode, binary=binary, skip_proxies=skip_proxies
    )["hooks"]["BeforeTool"][0]

    filtered = [
        entry
        for entry in before_list
        if not (
            isinstance(entry, dict)
            and any(
                isinstance(h, dict) and "token-cutter" in str(h.get("command", ""))
                for h in entry.get("hooks", [])
            )
        )
    ]
    filtered.append(desired_entry)
    hooks_section["BeforeTool"] = filtered

    _write_json(settings_path, existing, dry_run=dry_run)
    return existing


def _merge_markdown_section(
    path: Path,
    section_body: str,
    *,
    dry_run: bool,
) -> str:
    block = f"{_SECTION_START}\n{section_body.rstrip()}\n{_SECTION_END}\n"
    if path.is_file():
        existing = path.read_text(encoding="utf-8")
        pattern = re.compile(
            re.escape(_SECTION_START) + r".*?" + re.escape(_SECTION_END) + r"\n?",
            re.DOTALL,
        )
        if pattern.search(existing):
            updated = pattern.sub(block, existing, count=1)
        else:
            sep = "" if (not existing or existing.endswith("\n\n")) else ("\n" if existing.endswith("\n") else "\n\n")
            updated = existing + sep + block
    else:
        updated = block

    _write_text(path, updated, dry_run=dry_run)
    return updated


def install_integration(
    platform: str,
    *,
    scope: str = "project",
    mode: Mode | str = Mode.CODE_SAFE,
    binary: str | None = None,
    skip_proxies: bool = False,
    project_root: str | Path | None = None,
    home_dir: str | Path | None = None,
    dry_run: bool = False,
) -> list[Path]:
    """Generate and install plugin/hook config files for an AI coding agent."""
    resolved_platform = normalize_platform(platform)
    if scope not in ("project", "global"):
        raise ValueError(f"Invalid scope {scope!r}. Expected 'project' or 'global'.")

    root = Path(project_root) if project_root is not None else Path.cwd()
    home = Path(home_dir) if home_dir is not None else Path.home()
    resolved_bin = binary or detect_binary_path()
    written: list[Path] = []

    if resolved_platform == "antigravity":
        base_dir = (
            home / ".gemini" / "config" / "plugins" / "token-cutter"
            if scope == "global"
            else root / ".agents" / "plugins" / "token-cutter"
        )
        plugin_path = base_dir / "plugin.json"
        hooks_path = base_dir / "hooks.json"
        _write_json(plugin_path, render_antigravity_plugin_json(), dry_run=dry_run)
        _write_json(
            hooks_path,
            render_antigravity_hooks_json(
                mode=mode, binary=resolved_bin, skip_proxies=skip_proxies
            ),
            dry_run=dry_run,
        )
        written.extend([plugin_path, hooks_path])

    elif resolved_platform == "claude-code":
        settings_path = (
            home / ".claude" / "settings.json"
            if scope == "global"
            else root / ".claude" / "settings.json"
        )
        _merge_claude_settings(
            settings_path,
            mode=mode,
            binary=resolved_bin,
            skip_proxies=skip_proxies,
            dry_run=dry_run,
        )
        written.append(settings_path)

    elif resolved_platform == "cursor":
        hooks_path = (
            home / ".cursor" / "hooks.json"
            if scope == "global"
            else root / ".cursor" / "hooks.json"
        )
        _merge_cursor_hooks(
            hooks_path,
            mode=mode,
            binary=resolved_bin,
            skip_proxies=skip_proxies,
            dry_run=dry_run,
        )
        written.append(hooks_path)
        if scope == "project":
            rule_path = root / ".cursor" / "rules" / "token-cutter.mdc"
            _write_text(rule_path, render_cursor_rule_mdc(mode=mode), dry_run=dry_run)
            written.append(rule_path)

    elif resolved_platform == "gemini-cli":
        settings_path = (
            home / ".gemini" / "settings.json"
            if scope == "global"
            else root / ".gemini" / "settings.json"
        )
        _merge_gemini_cli_settings(
            settings_path,
            mode=mode,
            binary=resolved_bin,
            skip_proxies=skip_proxies,
            dry_run=dry_run,
        )
        written.append(settings_path)

    elif resolved_platform == "codex":
        agents_md = (
            home / ".codex" / "AGENTS.md"
            if scope == "global"
            else root / "AGENTS.md"
        )
        _merge_markdown_section(
            agents_md,
            render_agent_instructions_md(mode=mode),
            dry_run=dry_run,
        )
        written.append(agents_md)

    elif resolved_platform == "windsurf":
        if scope == "global":
            rules_path = home / ".codeium" / "windsurf" / "memories" / "global_rules.md"
            _merge_markdown_section(
                rules_path,
                render_agent_instructions_md(mode=mode),
                dry_run=dry_run,
            )
            written.append(rules_path)
        else:
            rules_path = root / ".windsurf" / "rules" / "token-cutter.md"
            _write_text(
                rules_path,
                render_agent_instructions_md(mode=mode),
                dry_run=dry_run,
            )
            written.append(rules_path)

    elif resolved_platform == "cline":
        rules_path = (
            home / "Documents" / "Cline" / "Rules" / "token-cutter.md"
            if scope == "global"
            else root / ".clinerules" / "token-cutter.md"
        )
        _write_text(
            rules_path,
            render_agent_instructions_md(mode=mode),
            dry_run=dry_run,
        )
        written.append(rules_path)

    elif resolved_platform == "roo-code":
        rules_path = (
            home / ".roo" / "rules" / "token-cutter.md"
            if scope == "global"
            else root / ".roo" / "rules" / "token-cutter.md"
        )
        _write_text(
            rules_path,
            render_agent_instructions_md(mode=mode),
            dry_run=dry_run,
        )
        written.append(rules_path)

    elif resolved_platform == "opencode":
        plugin_path = (
            home / ".config" / "opencode" / "plugins" / "token-cutter.ts"
            if scope == "global"
            else root / ".opencode" / "plugins" / "token-cutter.ts"
        )
        _write_text(plugin_path, render_opencode_plugin_ts(mode=mode), dry_run=dry_run)
        written.append(plugin_path)

    elif resolved_platform == "copilot":
        if scope == "global":
            hooks_path = home / ".copilot" / "hooks" / "token-cutter.json"
            _write_json(
                hooks_path,
                render_copilot_hooks_json(
                    mode=mode, binary=resolved_bin, skip_proxies=skip_proxies
                ),
                dry_run=dry_run,
            )
            written.append(hooks_path)
        else:
            hooks_path = root / ".github" / "hooks" / "token-cutter.json"
            instr_path = root / ".github" / "instructions" / "token-cutter.instructions.md"
            _write_json(
                hooks_path,
                render_copilot_hooks_json(
                    mode=mode, binary=resolved_bin, skip_proxies=skip_proxies
                ),
                dry_run=dry_run,
            )
            _write_text(
                instr_path,
                render_copilot_instructions_md(mode=mode),
                dry_run=dry_run,
            )
            written.extend([hooks_path, instr_path])

    return written
