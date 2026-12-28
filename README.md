# token_cutter

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-brightgreen.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![Dependencies: None](https://img.shields.io/badge/dependencies-none-success.svg)](pyproject.toml)

A lightweight, zero-dependency Python plugin and CLI that strips redundant whitespace from prompts, LLM chat message histories, tool outputs, and files so LLMs don't burn tokens on formatting bloat.

## Why `token_cutter`?

Prompts, scraped docs, diffs, and CLI tool outputs often contain trailing spaces, runs of blank lines, CRLF endings, ANSI color codes, and invisible Unicode whitespace (`NBSP`, zero-width spaces, BOM). Tokenizers encode that noise into extra tokens on every turn. `token_cutter` removes it deterministically—safely preserving indentation for code by default, or compacting aggressively when maximum token savings matter.

## Features

- **Configurable compaction modes**:
  - `code-safe` *(default)*: trims trailing spaces/tabs, caps consecutive blank lines (`max_blank_lines=1`), trims outer blank lines, normalizes CRLF and Unicode whitespace, and **preserves leading indentation** and inline alignment.
  - `aggressive`: removes leading indentation, collapses repeated horizontal whitespace (`[ \t]+` → single space), removes empty lines, and optionally joins lines (`collapse_newlines=True`).
  - **Markdown fenced code block protection**: keep `` ``` `` / `~~~` blocks intact while compacting surrounding prose.
  - **ANSI stripping**: strip terminal escape codes from command/tool output.
- **Plugin & Middleware (`TokenCutterPlugin`)**:
  - Compacts prompts, files, tool outputs (strings, lists, nested dicts), and chat messages in **OpenAI, Anthropic, LiteLLM, and Gemini** formats.
  - Sync & async decorators: `@plugin.wrap_tool`, `@plugin.wrap_llm`, and `@plugin.wrap_chat_completions`.
  - Duck-typed `before_model_callback` and `after_tool_callback` hooks for agent frameworks (such as Google ADK).
  - Composable `PluginPipeline`, pluggable `token_counter`, and cumulative `SessionStats`.
- **Automatic AI Coding Agent Plugins & Rules**:
  - One-command installer (`token-cutter init <platform>`) for **Antigravity**, **Claude Code**, **Cursor**, **Gemini CLI**, **OpenAI Codex**, **Windsurf**, **Cline**, **Roo Code**, **OpenCode**, and **GitHub Copilot**.
  - Composes cleanly alongside other CLI token-reduction proxies like [`rtk`](https://github.com/rtk-ai/rtk) (preserves existing hooks/rules on install, with optional `--skip-proxies` to avoid double-wrapping `rtk`-prefixed commands).
- **CLI (`token-cutter` / `python -m token_cutter`)**:
  - Works on `stdin`, files (including `--in-place`), JSON LLM message payloads (`--json-messages`), wrapped shell commands (`token-cutter exec -- <cmd>`), and agent hooks (`token-cutter hook <platform>`).

## Installation

Requires **Python 3.9+** with zero runtime dependencies.

### Using `venv` + `pip`

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### Using `uv`

```bash
python3 -m venv .venv
uv pip install --python .venv/bin/python -e .
source .venv/bin/activate
```

Verify the install:

```bash
token-cutter --version
```

## Input & Output Examples

### 1. Python Code (`code-safe` mode — default)

Trims trailing spaces and collapses extra blank lines while keeping indentation intact:

**Input** *(95 chars, ~24 tokens — trailing spaces marked as `·`)*:

```python


def greet(name):···
    if name:···
        return f'Hi, {name}!'···



    return 'Hi!'···

```

**Output** *(77 chars, ~20 tokens — saved 18 chars / 18.9%)*:

```python
def greet(name):
    if name:
        return f'Hi, {name}!'

    return 'Hi!'
```

### 2. Prose / Prompt (`aggressive` mode)

Strips leading indentation, repeated inline spaces, and blank lines:

**Input** *(126 chars, ~32 tokens)*:

```text

   Summarize   the   quarterly   report    below:   



      - Revenue    grew    18%   
      - Churn      dropped  4%   

```

**Command:** `token-cutter -m aggressive --stats`

**Output** *(75 chars, ~19 tokens — saved 51 chars / 40.5%)*:

```text
Summarize the quarterly report below:
- Revenue grew 18%
- Churn dropped 4%
```

```text
[token-cutter] chars: 126 -> 75 (saved 51, 40.5%) | est. tokens: 32 -> 19 (saved ~13)
```

### 3. Markdown Prompt with Fenced Code Block

Using `code-safe` with `--collapse-inline --preserve-code-blocks` compacts prose spaces while protecting code blocks:

**Input** *(102 chars, ~26 tokens)*:

````markdown
Explain    why   this    fails:   


```python
x   =   1   
    y  =  2
```


Keep    it    short.   
````

**Output** *(76 chars, ~19 tokens — saved 26 chars / 25.5%)*:

````markdown
Explain why this fails:

```python
x   =   1
    y  =  2
```

Keep it short.
````

### 4. LLM Chat Messages (`TokenCutterPlugin.process_messages`)

Prompts are compacted aggressively while `tool` messages keep indentation and strip ANSI escape codes:

**Input** *(165 content chars, ~42 tokens)*:

```json
[
  {"role": "system", "content": "  You   are   a   concise   assistant.  "},
  {"role": "user", "content": "  Check    this   build   log:   \n\n\n  what failed?  "},
  {"role": "tool", "content": "\u001b[31mERROR:\u001b[0m   test_auth failed   \n\n\n    AssertionError: 401 != 200   "}
]
```

**Output** *(119 content chars, ~31 tokens — saved 46 chars / 27.9%)*:

```json
[
  {"role": "system", "content": "You are a concise assistant."},
  {"role": "user", "content": "Check this build log:\nwhat failed?"},
  {"role": "tool", "content": "ERROR:   test_auth failed\n\n    AssertionError: 401 != 200"}
]
```

### 5. Wrapped Shell Command Output (`token-cutter exec`)

Strips ANSI color codes, repeated spaces, and extra blank lines while preserving the wrapped command's exit code:

**Raw command stdout** *(119 chars, ~30 tokens)*:

```text
\x1b[32mPASS\x1b[0m   tests/test_core.py   


\x1b[32mPASS\x1b[0m   tests/test_plugin.py   


\x1b[32mPASS\x1b[0m   tests/test_cli.py   
```

**Command:** `token-cutter exec -m aggressive --stats -- <test-command>`

**Output** *(72 chars, ~18 tokens — saved 47 chars / 39.5%)*:

```text
PASS tests/test_core.py
PASS tests/test_plugin.py
PASS tests/test_cli.py
```

```text
[token-cutter] chars: 119 -> 72 (saved 47, 39.5%) | est. tokens: 30 -> 18 (saved ~12)
```

## Automatic Agent Integrations (Antigravity, Claude Code, Cursor, Gemini CLI, Codex, Windsurf, Cline, Roo Code, OpenCode, Copilot)

Once `token-cutter` is installed, you can wire it into your AI coding agent so verbose shell/tool outputs (and chat messages in OpenCode) are compacted **automatically** on every turn.

### One-Command Setup (`token-cutter init`)

```bash
# Antigravity (defaults to --scope global: ~/.gemini/config/plugins/token-cutter/)
token-cutter init antigravity

# Claude Code (merges PreToolUse Bash hook into .claude/settings.json or ~/.claude/settings.json)
token-cutter init claude-code --scope global

# Cursor (merges beforeShellExecution hook into .cursor/hooks.json + .cursor/rules/token-cutter.mdc)
token-cutter init cursor --scope global

# Gemini CLI (merges BeforeTool hook on run_shell_command into .gemini/settings.json or ~/.gemini/settings.json)
token-cutter init gemini-cli --scope global

# OpenAI Codex (idempotently merges section into AGENTS.md or ~/.codex/AGENTS.md)
token-cutter init codex --scope global

# Windsurf, Cline, and Roo Code (writes/merges agent rules)
token-cutter init windsurf --scope project
token-cutter init cline --scope project
token-cutter init roo-code --scope project

# OpenCode v2 (writes .opencode/plugins/token-cutter.ts or ~/.config/opencode/plugins/token-cutter.ts)
token-cutter init opencode --scope global

# GitHub Copilot (writes .github/hooks/token-cutter.json + .github/instructions/token-cutter.instructions.md)
token-cutter init copilot --scope project

# Or preview / install all at once
token-cutter init all --dry-run
```

Pass `-m aggressive` if you want aggressive compaction by default instead of `code-safe`, or `--skip-proxies` if you already use [`rtk`](https://github.com/rtk-ai/rtk) and want `token-cutter` hooks to skip commands already prefixed with `rtk`:

```bash
token-cutter init claude-code --scope global -m aggressive --skip-proxies
```

### Using Alongside `rtk` (and Other CLI Proxies)

`token-cutter` is designed to work smoothly alongside tools like [`rtk-ai/rtk`](https://github.com/rtk-ai/rtk) without blocking or interfering with them:
- **Never blocks `rtk` by default**: `token-cutter` hooks automatically skip commands already prefixed with `rtk` (returning `{}`), so `rtk` handles its supported commands untouched while `token-cutter` compacts everything else.
- **Non-destructive config merging**: `token-cutter init` appends idempotently into shared hook/instruction files (`.claude/settings.json`, `.cursor/hooks.json`, `.gemini/settings.json`, `AGENTS.md`, Windsurf `global_rules.md`) without overwriting existing `rtk` hooks or rules.
- **Optional opt-in wrapping**: pass `--no-skip-proxies` (or set `TOKEN_CUTTER_WRAP_PROXIES=1`) if you explicitly want `token-cutter` hooks to wrap `rtk` outputs as well.

### How Each Integration Works

| Platform | Installed Files | Mechanism | Compacted Automatically |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `plugin.json` + `hooks.json` in `~/.gemini/config/plugins/token-cutter/` *(global required for hooks)* | `PreToolUse` hook on `run_command` calling `token-cutter hook antigravity` | Shell command outputs (`stdout`/`stderr` + ANSI stripped) |
| **Claude Code** | `PreToolUse` hook merged into `~/.claude/settings.json` (or `.claude/settings.json`), plus bundled `.claude-plugin/plugin.json` & `hooks/hooks.json` | `PreToolUse` on `Bash` (and optional `PostToolUse`) calling `token-cutter hook claude-code` | Bash command outputs & non-file tool outputs |
| **Cursor** | `beforeShellExecution` hook merged into `~/.cursor/hooks.json` (or `.cursor/hooks.json`) + `.cursor/rules/token-cutter.mdc` | `beforeShellExecution` hook calling `token-cutter hook cursor` | Shell command outputs (`stdout`/`stderr` + ANSI stripped) |
| **Gemini CLI** | `BeforeTool` hook merged into `~/.gemini/settings.json` (or `.gemini/settings.json`) | `BeforeTool` on `run_shell_command` calling `token-cutter hook gemini-cli` | Shell command outputs (`stdout`/`stderr` + ANSI stripped) |
| **OpenAI Codex** | Section merged into `AGENTS.md` (or `~/.codex/AGENTS.md`) | Agent instructions for wrapping verbose commands with `token-cutter exec` | Verbose shell commands run by Codex |
| **Windsurf / Cline / Roo Code** | `.windsurf/rules/token-cutter.md` (or `global_rules.md`), `.clinerules/token-cutter.md`, `.roo/rules/token-cutter.md` | Agent rules for wrapping verbose commands with `token-cutter exec` | Verbose shell commands run by the agent |
| **OpenCode** (v2+) | `~/.config/opencode/plugins/token-cutter.ts` (or `.opencode/plugins/token-cutter.ts`) | Native v2 TS plugin (`{ id, setup(ctx) }`) using `ctx.tool.hook("execute.after")` + `ctx.session.hook("context")` | Tool outputs (`tool-result` / `role: "tool"`); user/system messages stay untouched unless `TOKEN_CUTTER_COMPACT_USER_INPUT=1` |
| **GitHub Copilot** | `.github/hooks/token-cutter.json` + `.github/instructions/token-cutter.instructions.md` | `preToolUse` hook calling `token-cutter hook copilot` + Copilot instructions | Shell/terminal command outputs |

### Direct Plugin Install from This Repo

The repository itself ships native manifests at its root and in `integrations/`:

- **Antigravity**: clone this repo directly into `~/.gemini/config/plugins/token-cutter` (contains root [plugin.json](plugin.json) and [hooks.json](hooks.json)).
- **Claude Code**: contains [.claude-plugin/plugin.json](.claude-plugin/plugin.json) and [hooks/hooks.json](hooks/hooks.json).
- **OpenCode**: copy [integrations/opencode/token-cutter.ts](integrations/opencode/token-cutter.ts) into `.opencode/plugins/` (override mode via `TOKEN_CUTTER_MODE=aggressive`).
- **GitHub Copilot**: copy [integrations/copilot/token-cutter.json](integrations/copilot/token-cutter.json) to `.github/hooks/` and [integrations/copilot/token-cutter.instructions.md](integrations/copilot/token-cutter.instructions.md) to `.github/instructions/`.

### Built-in Safety Guardrails

- **Never mutates user/system input silently by default**: agent hooks compact tool/shell outputs only, and `TokenCutterPlugin` / OpenCode leave user, system, and assistant messages untouched unless explicitly opted in (`compact_user_messages=True` / `TOKEN_CUTTER_COMPACT_USER_INPUT=1`).
- **Preserves shell history suppression (`ignorespace`)**: any shell command starting with leading whitespace (`" "` or `"\t"`) is skipped completely by hooks so `HISTCONTROL=ignorespace` / `HIST_IGNORE_SPACE` is never defeated and secret commands are not rewritten into wrapper args.
- **Preserves Bash/Zsh shell semantics**: wrapped commands run under your detected `bash`/`zsh` (falling back to `sh`), so `[[ ... ]]`, `source`, `<(...)`, pipes (`|`), `&&`, `cd`, and redirections continue to work normally.
- **Streams output in O(1) memory & preserves binary stdout**: `token-cutter exec` compacts `stdout`/`stderr` incrementally line-by-line via `StreamCompactor` and passes binary streams containing NUL bytes through untouched.
- **Never breaks exact-match file edits, Markdown, or unified diffs**: file-reading tools (`read_file`, `Read`, `view_file`) are left untouched, `code-safe` preserves single-space blank context lines (`" "`) inside unified diff `@@ ... @@` hunks, and `markdown` mode (`preserve_markdown_breaks=True`) preserves `\n\n` paragraph breaks and CommonMark two-space hard line breaks (`"  \n"`).
- **Skips interactive, streaming, and dev-server processes**: daemons (`IsDaemon`, `run_in_background`), trailing `&`, `tail -f`, `docker logs -f`, `kubectl logs -f`, `npm run dev`, `uvicorn`, `--watch` commands, editors (`vim`, `nano`), `ssh`, bare/env-prefixed REPLs (`FOO=1 python3`), and already-wrapped commands are skipped automatically.
- **Never auto-allows destructive or privileged commands**: commands invoking `sudo`, `rm`, `chmod`, `kill`, `git push`/`reset`/`clean`/`format-patch`/`apply`, `kubectl delete`, `terraform apply`, or `curl ... | sh` are never rewritten (hook returns `{}` so the host's native safety checks run untouched). You can also pass `--decision ask` on `token-cutter hook antigravity` for strict confirmation.
- **Fails open**: malformed or empty hook payloads return `{}` so tool execution is never blocked.

## Compaction Modes & `CutConfig`

| Option | `code-safe` (default) | `markdown` | `aggressive` | Description |
| :--- | :---: | :---: | :---: | :--- |
| `max_blank_lines` | `1` | `1` | `0` | Max consecutive empty lines kept (`1` preserves `\n\n` paragraph breaks) |
| `strip_trailing_whitespace` | `True` | `True` | `True` | Strip trailing spaces/tabs per line |
| `strip_outer_whitespace` | `True` | `True` | `True` | Trim leading/trailing blank lines |
| `preserve_indentation` | `True` | `True` | `False` | Keep leading spaces/tabs on each line |
| `collapse_inline_spaces` | `False` | `False` | `True` | Collapse repeated horizontal whitespace |
| `collapse_newlines` | `False` | `False` | `False` | Join soft-wrapped prose lines with spaces (preserving `\n\n` breaks when `preserve_code_blocks=True`) |
| `preserve_code_blocks` | `True` | `True` | `False` | Protect Markdown fenced code blocks |
| `preserve_markdown_breaks` | `False` | `True` | `False` | Preserve CommonMark two-space hard line breaks (`"  \n"`) outside code fences |
| `normalize_unicode_spaces` | `True` | `True` | `True` | Normalize NBSP/Unicode spaces & drop zero-width chars |
| `strip_ansi` | `False` (`True` in `for_tool_output`) | `False` | `False` | Strip ANSI terminal escape sequences |
| `dedent_common_indent` | `False` | `False` | `False` | Remove shared leading indent across all lines |
| `keep_final_newline` | `False` | `False` | `False` | Preserve a single trailing `\n` if present |

Any preset can be customized with `CutConfig.for_mode(mode, **overrides)` or `CutConfig.for_tool_output(mode, **overrides)`.

## Python Usage

### Core Functions

```python
from token_cutter import CutConfig, Mode, cut, cut_file, cut_with_stats

raw_code = "def add(a, b):   \n\n\n\n    return a + b   \n"
clean_code = cut(raw_code)  # default: Mode.CODE_SAFE
# "def add(a, b):\n\n    return a + b"

raw_prose = "  Hello    world   \n\n\n  Next    line  "
result = cut_with_stats(raw_prose, mode=Mode.AGGRESSIVE)
print(result.text)  # "Hello world\nNext line"
print(
    f"Saved {result.chars_saved} chars "
    f"(~{result.estimated_tokens_saved} tokens, {result.reduction_pct:.1f}%)"
)

# Collapse inline spaces in prose while protecting Markdown fenced code blocks
cfg = CutConfig.for_mode(
    Mode.CODE_SAFE,
    collapse_inline_spaces=True,
    preserve_code_blocks=True,
)
clean_markdown = cut(markdown_text, config=cfg)

# Compact a file (preview or in-place)
file_result = cut_file("notes.md", mode=Mode.CODE_SAFE, in_place=True)
```

### `TokenCutterPlugin` (Prompts, Messages, and Tool Outputs)

```python
from token_cutter import CutConfig, Mode, TokenCutterPlugin

plugin = TokenCutterPlugin(
    mode=Mode.CODE_SAFE,
    prompt_config=CutConfig.for_mode(Mode.CODE_SAFE, collapse_inline_spaces=True),
    tool_output_config=CutConfig.for_tool_output(Mode.CODE_SAFE),  # also strips ANSI
)

# 1. Compact chat messages (OpenAI, Anthropic, LiteLLM, or Gemini schemas)
messages = plugin.process_messages([
    {"role": "system", "content": "  You   are   a   concise assistant.  "},
    {"role": "user", "content": "  Summarize   these logs:  \n\n\n\n..."},
    {"role": "tool", "content": "\x1b[32mPASS   \x1b[0m\n\n\n    42 tests"},
])

# 2. Wrap sync or async tool functions so outputs are compacted before reaching the LLM
@plugin.wrap_tool
def read_logs(path: str) -> str:
    return open(path, encoding="utf-8").read()

# 3. Wrap sync or async LLM calls (compacts prompt, messages, contents, system kwargs)
@plugin.wrap_llm
def ask_llm(prompt: str, *, system: str = "") -> str:
    ...

# 4. Inspect cumulative session savings
print(
    f"Calls: {plugin.stats.calls} | "
    f"Saved {plugin.stats.chars_saved} chars "
    f"(~{plugin.stats.estimated_tokens_saved} tokens, {plugin.stats.reduction_pct:.1f}%)"
)
```

### Framework Callbacks (e.g., Google ADK)

`TokenCutterPlugin` implements duck-typed `before_model_callback` and `after_tool_callback` methods:

```python
plugin = TokenCutterPlugin(mode=Mode.CODE_SAFE)

agent = LlmAgent(
    name="assistant",
    model="gemini-2.5-flash",
    before_model_callback=plugin.before_model_callback,
    after_tool_callback=plugin.after_tool_callback,
)
```

### Custom Token Counter & `PluginPipeline`

By default, token savings are estimated using a fast dependency-free heuristic (`ceil(len(text) / 4)`). You can plug in an exact tokenizer (such as `tiktoken`) and chain multiple plugins with `PluginPipeline`:

```python
from token_cutter import Mode, PluginPipeline, TokenCutterPlugin

cutter = TokenCutterPlugin(
    mode=Mode.AGGRESSIVE,
    token_counter=lambda text: len(text.split()),  # or tiktoken encoder
)
pipeline = PluginPipeline([cutter])
clean = pipeline.process_prompt("  Hello    from   pipeline  ")
```

## CLI Usage

```bash
# Compact stdin (code-safe by default) and print savings to stderr
cat prompt.txt | token-cutter --stats

# Aggressive mode on a file
token-cutter -m aggressive notes.txt

# Compact files in place
token-cutter --in-place src/app.py

# Compact a JSON array of LLM chat messages (or {"messages": [...]})
token-cutter --json-messages --stats < messages.json

# Run a shell command and compact its stdout/stderr (ANSI codes stripped, exit code preserved)
token-cutter exec --stats -- git diff
token-cutter exec -m aggressive -- pytest -q

# Install automatic agent integrations
token-cutter init antigravity --scope global
token-cutter init claude-code --scope global
token-cutter init opencode --scope project
token-cutter init copilot --scope project
```

You can also invoke the CLI via `python -m token_cutter`.

### Key CLI Flags

| Flag | Description |
| :--- | :--- |
| `-m, --mode {code-safe,aggressive}` | Select preset compaction mode (default: `code-safe`) |
| `--max-blank-lines N` | Override maximum consecutive blank lines |
| `--collapse-inline` / `--no-collapse-inline` | Toggle collapsing repeated inline spaces/tabs |
| `--preserve-indent` / `--no-preserve-indent` | Toggle preserving leading indentation |
| `--preserve-code-blocks` / `--no-preserve-code-blocks` | Toggle Markdown code block protection |
| `--collapse-newlines` | Join non-code lines with single spaces |
| `--strip-ansi` / `--no-strip-ansi` | Strip ANSI escape codes (default `True` in `exec`) |
| `--dedent` | Remove common leading indentation |
| `-i, --in-place` | Modify input files in place |
| `--json-messages` | Compact JSON message lists or `{"messages": [...]}` objects |
| `--stats` | Print character and estimated token savings to `stderr` |
| `--update` / `update` | Pull the latest `token-cutter` updates from git (`git pull --ff-only`) |
| `exec -- <cmd...>` | Execute a shell command and compact its `stdout`/`stderr` |
| `hook <platform>` | Process an agent hook JSON payload on `stdin` (`antigravity`, `claude-code`, `copilot`) |
| `init <platform\|all>` | Install automatic plugin/hook config (`--scope project\|global`, `--dry-run`) |

## Project Layout

```text
token_cutter/
├── pyproject.toml
├── README.md
├── LICENSE
├── plugin.json                         # Antigravity native plugin manifest
├── hooks.json                          # Antigravity PreToolUse hook config
├── .claude-plugin/plugin.json          # Claude Code plugin manifest
├── hooks/hooks.json                    # Claude Code hook config
├── integrations/
│   ├── opencode/token-cutter.ts        # OpenCode native TypeScript plugin
│   └── copilot/                        # GitHub Copilot hook & instructions
├── src/token_cutter/
│   ├── __init__.py                     # Public package exports
│   ├── __main__.py                     # python -m token_cutter entrypoint
│   ├── core.py                         # CutConfig, Mode, cut(), cut_with_stats(), cut_file()
│   ├── plugin.py                       # TokenCutterPlugin, PluginPipeline, SessionStats, hooks
│   ├── hooks.py                        # Agent hook handlers & `token-cutter init` installer
│   └── cli.py                          # token-cutter CLI (exec, hook, init)
└── tests/
    ├── test_core.py
    ├── test_plugin.py
    ├── test_hooks.py
    └── test_cli.py
```

## Development & Tests

Run the test suite using the installed virtual environment:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Or without installing:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
