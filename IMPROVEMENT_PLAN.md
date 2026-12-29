# Token Cutter: Improvement Plan

Status: **awaiting approval**. No production code has been changed.
Reviewed: commit `fe631ac`, 2026-12-29, Python 3.9.6 on macOS.

## Summary

1. **The core engine is solid.** All 48 existing tests ran (47 passed, 1 skipped), it is fast, and it never dropped a visible character in our samples.
2. **The agent hooks are the main risk.** Two of them use response fields the host does not document, and some destructive commands can be auto-approved.
3. **The default mode saves almost nothing on typical content.** On six real samples from this repo, `code-safe` saved 0.0–0.2% of real tokens. Large savings came only from ANSI-coloured output or from `aggressive` mode, which destroys indentation.

Recommended order: fix hook safety, then data loss, then robustness, then maintainability.

---

## 1. Current application overview

### What it does

Token Cutter removes redundant whitespace, ANSI colour codes and invisible Unicode characters from text before it reaches an LLM. It does not summarize or remove words. It has no runtime dependencies.

### Architecture

| File | Responsibility |
| :--- | :--- |
| `src/token_cutter/core.py` | `CutConfig`, `cut()`, `cut_file()`, and `StreamCompactor` for streamed output |
| `src/token_cutter/plugin.py` | `TokenCutterPlugin`: chat messages, tool outputs, decorators, Google ADK callbacks, statistics |
| `src/token_cutter/cli.py` | Commands: file/stdin, `exec`, `hook`, `init`, `update` |
| `src/token_cutter/hooks.py` | Hook handlers for 5 agents and config installers for 10 |
| `integrations/opencode/token-cutter.ts` | A TypeScript copy of the algorithm |

With an agent hook installed, the flow is:

```text
agent wants to run `pytest`
  -> token-cutter hook <platform>       decides whether to wrap the command
  -> token-cutter exec -- zsh -c pytest runs it and compacts the output
  -> compacted output reaches the model
```

### Algorithm (`cut()`)

1. Convert CRLF and CR to LF.
2. Optionally strip ANSI codes. This is on for tool output.
3. Remove zero-width characters and turn Unicode spaces into plain spaces.
4. For each line, track whether it is in a Markdown fence or a diff hunk, then trim trailing whitespace. Depending on mode, also collapse inline spaces and remove indentation.
5. Limit consecutive blank lines, then trim blank lines at the start and end.

Token counts are estimated as `ceil(characters / 4)`. Callers can supply a real tokenizer.

| Mode | Indentation | Inline spaces | Max blank lines |
| :--- | :--- | :--- | :--- |
| `code-safe` (default) | kept | kept | 1 |
| `markdown` | kept | kept, plus two-space line breaks | 1 |
| `aggressive` | **removed** | collapsed | 0 |

### Examples

| Mode | Input | Output |
| :--- | :--- | :--- |
| `code-safe` | `"def f():   \n\n\n\n    return 1  \n"` | `"def f():\n\n    return 1"` |
| `aggressive` | `"  Hello    world  \n\n\n  Next   line "` | `"Hello world\nNext line"` |
| `aggressive` on Python (harmful) | `"def f():\n    if x:\n        return 1\n    return 2"` | `"def f():\nif x:\nreturn 1\nreturn 2"` |

---

## 2. Identified problems

Unless marked otherwise, each problem was reproduced by running the code.

### 2.1 Hooks

| # | Problem | Evidence |
| :--- | :--- | :--- |
| H1 | **Destructive commands pass the safety filter.** The filter is a list of bad commands and is easy to miss. The Cursor hook answers `"permission": "allow"` and the Antigravity hook defaults to `"decision": "allow"`. | Accepted for wrapping: `(rm -rf x)`, `find . -delete`, `ls \| xargs rm -rf`, `bash -c 'rm -rf x'`, `git -C . push --force`, and `rm` on the second line of a command. The README says these are never auto-allowed. |
| H2 | **Cursor output is probably never compacted.** `init cursor` installs `beforeShellExecution`, but Cursor's docs list `updated_input` only for `preToolUse`. If so, the hook only auto-approves commands. | From documentation; not tested in a live Cursor. |
| H3 | **Copilot uses the wrong field.** The code returns `updatedArgs`; GitHub documents `modifiedArgs`. | From documentation; not tested live. The unit test asserts the wrong name. |
| H4 | **Claude Code `PostToolUse` puts its result in the wrong place.** `updatedToolOutput` must be inside `hookSpecificOutput`; the code returns it at the top level. `init` does not install this hook, so only manual setups are affected. | From documentation; not tested live. |
| H5 | **`cd` stops persisting.** Wrapped commands run in a child shell, so `cd`, `export` and `source` are lost when it exits. The README says `cd` keeps working. | `cd /usr` through `exec` left the directory unchanged. |
| H6 | **User permission rules may stop matching.** Claude Code checks rules against the rewritten command, so a rule for `npm publish` may not match `token-cutter exec -- zsh -c 'npm publish'`. | Inferred from documentation; not tested live. |
| H7 | **`init` deletes other people's hooks.** If a user's own hook shares a matcher group with token-cutter, re-running `init` removes both. The Gemini merge uses the same logic. | A `my-audit` hook disappeared from a Claude settings file. |
| H8 | **Mid-command background jobs block.** `server & sleep 2` is wrapped, and `exec` waits for the background process too. | `sleep 3 & echo hi`: 3.07 s through `exec`, 0.01 s directly with output discarded. |

### 2.2 Loss of information

| # | Problem | Evidence |
| :--- | :--- | :--- |
| L1 | **Diffs can be corrupted.** Trailing spaces are significant in a diff, but they are trimmed. | Two of three compacted diffs failed `git apply --check`; all three originals passed. A whitespace-only change appears as `-foo` / `+foo`. |
| L2 | **`cat file` no longer matches the file.** Two blank lines become one, so an agent's exact-match edit can fail. | Text shown for a normal PEP 8 file was not found in that file. |
| L3 | **Joined emoji and some scripts are altered.** Zero-width joiners carry meaning. | The family emoji became three separate people; Persian `می‌خواهم` lost its joiner. |
| L4 | **`--in-place` changes more than expected.** It converts CRLF files to LF, reduces PEP 8 double blank lines, and changes multi-line strings. | `a  \r\nb\r\n` became `a\nb\n`. |
| L5 | **Fenced code is not left intact**, although the README says so. Blank lines and trailing spaces inside fences are still removed, and diffs inside a fence lose context lines. | A fenced diff with two blank context lines came out with one. |
| L6 | **Non-UTF-8 output is corrupted.** Binary data is protected only from the first line containing a NUL byte. | A PNG header and a Latin-1 `é` were replaced with U+FFFD. |

### 2.3 Bugs and edge cases

| # | Problem | Evidence |
| :--- | :--- | :--- |
| B1 | **`token-cutter update` can pull the wrong repository.** It uses the first `.git` found above the package, which can be the user's own project when installed in that project's virtualenv. | The lookup returned the user's project folder in a simulated layout. |
| B2 | Exit codes are wrong when a command is killed by a signal. | SIGTERM gave 241; the shell convention is 143. |
| B3 | Bad input causes tracebacks. | `exec --max-blank-lines -1`, `--json-messages` with `[1,2]`, and a non-UTF-8 file. |
| B4 | A closed pipe prints an error (`exec -- yes \| head -1`). | `BrokenPipeError` on stderr. |
| B5 | Progress bars are not reduced, and `cut()` and `StreamCompactor` treat `\r` differently. | 60,000 random inputs: no mismatches without `\r`; about 19,000 with it. |
| B6 | Common `tput sgr0` output is only partly stripped. | `\x1b(B` remains in the text. |
| B7 | `exec --stats` counts tokens line by line and rounds each up. | 1,000 two-character lines: 1,000 estimated tokens, versus 500 from `cut()`. |
| B8 | A line such as `` ```x``` is inline `` is treated as an unclosed fence, so later prose is not compacted. | Reproduced. |
| B9 | Some tool-result formats are ignored: OpenAI `role: "function"`, Gemini `functionResponse`, and OpenAI Responses `input` lists. | All three were returned unchanged. |

### 2.4 Performance

Speed is good overall (see section 4), with one real bottleneck:

- **P1: slow on long runs of spaces.** The trailing-space regex is quadratic. One line with 10,000 / 20,000 / 40,000 inner spaces took 0.2 / 0.8 / 3.1 s.
- Each hooked command costs about 65 ms extra, from two Python start-ups. This is acceptable, but it is poor value when nothing is saved.

### 2.5 Unnecessary complexity

- The line-processing logic exists **four times**: `cut()`, `StreamCompactor`, the TypeScript template in `hooks.py`, and the TypeScript file in `integrations/`.
- `CutConfig.for_mode()` repeats every default for every mode.
- The Claude and Gemini settings merges are nearly identical, which is why H7 affects both.
- `init --skip-proxies` has no practical effect, because skipping is already the default.

### 2.6 Missing tests and documentation

- Branch-aware coverage is 81%: `core.py` 94%, `plugin.py` 84%, `hooks.py` 78%, `cli.py` 71%.
- There is no CI and no test of the TypeScript plugin. Hook tests check our own field names, not the vendors'.
- The README omits `markdown` from the `--mode` options and `preserve_diff_context` from the option table. Its "never" claims about diffs, exact edits, `cd` and risky commands are not accurate.

### 2.7 Corrections to the earlier analysis files

`ANALYSIS.md`, `IMPROVEMENTS_ROADMAP.md` and `PRACTICAL_TESTS.md` contain claims that did not hold up:

| Earlier claim | Finding |
| :--- | :--- |
| Markdown hard breaks are lost (top priority) | **Not a bug.** Lines with 2 or 3 trailing spaces both keep exactly 2 in `markdown` mode. |
| Nested message content is unsupported | **Already works.** Text blocks are compacted and image blocks are untouched. User messages are opt-in by design. |
| `.gitignore` is missing | **It exists** (223 lines). |
| Real savings are higher than reported | **Usually the opposite.** See section 4. |
| "Production-ready", nothing critical | **Not for the hooks**, given H1–H8. |

---

## 3. Prioritized improvement roadmap

Effort is the time for Claude Code to write and test each change. It excludes your review and live checks inside each agent. **S** is about 1–2 minutes, **M** about 3–5 minutes.

### High priority

#### 1. Wrap only known-safe commands
- **Problem:** H1, H5, H8, L2, and most of H6.
- **Solution:** Replace the list of bad commands with a short list of good ones: test runners, `git diff/log/status`, linters, builds. Every part of a pipeline must be on the list. Leave alone anything with multiple lines, `$(...)`, backticks, redirects or `&`. Make Antigravity default to `ask`.
- **Benefit:** Unknown commands go through the agent's normal checks. It also removes several long regexes.
- **Trade-off:** Fewer commands are compacted.
- **Effort:** M
- **Files:** `src/token_cutter/hooks.py`, `src/token_cutter/cli.py`, `tests/test_hooks.py`, `README.md`

#### 2. Correct the hook response formats
- **Problem:** H2, H3, H4.
- **Solution:** Use `modifiedArgs` for Copilot. Nest the Claude Code `PostToolUse` result. Install Cursor's `preToolUse` hook instead of `beforeShellExecution`, and remove the old entry on re-install.
- **Benefit:** The integrations do what the README says.
- **Effort:** S, plus a manual check in each agent
- **Files:** `src/token_cutter/hooks.py`, `tests/test_hooks.py`, `README.md`

#### 3. Keep other hooks during `init`
- **Problem:** H7.
- **Solution:** One shared merge helper that removes only token-cutter's own hook from a group.
- **Benefit:** No loss of user configuration, and less duplicate code.
- **Effort:** S
- **Files:** `src/token_cutter/hooks.py`, `tests/test_hooks.py`

#### 4. Preserve diffs exactly
- **Problem:** L1, and the diff part of L5.
- **Solution:** In `code-safe` and `markdown`, copy lines inside a diff hunk unchanged apart from ANSI codes, including inside fences. Use the hunk header's line counts to find its end.
- **Benefit:** Diffs still apply, and whitespace changes stay visible.
- **Effort:** M
- **Files:** `src/token_cutter/core.py`, both TypeScript copies, `tests/test_core.py`

#### 5. Make `update` safe
- **Problem:** B1.
- **Solution:** Pull only if the repository's `pyproject.toml` names `token-cutter`; otherwise print upgrade instructions.
- **Benefit:** Never changes a user's own project.
- **Effort:** S
- **Files:** `src/token_cutter/cli.py`, `tests/test_cli.py`

### Medium priority

#### 6. Stop altering meaningful characters
- **Problem:** L3.
- **Solution:** Keep U+200C and U+200D. Continue removing U+200B, U+2060 and the BOM.
- **Benefit:** Emoji, Persian and Indic text survive.
- **Effort:** S
- **Files:** `src/token_cutter/core.py`, both TypeScript copies, `tests/test_core.py`

#### 7. Make `--in-place` conservative
- **Problem:** L4.
- **Solution:** Keep the original line endings, and allow two blank lines by default for in-place edits. Document that multi-line strings may change.
- **Benefit:** Smaller, less surprising file changes.
- **Effort:** S
- **Files:** `src/token_cutter/core.py`, `src/token_cutter/cli.py`, `tests/test_core.py`, `README.md`

#### 8. Make `exec` and the CLI robust
- **Problem:** L6, B2, B3, B4.
- **Solution:** Pass undecodable lines through as raw bytes, return `128 + signal`, handle closed pipes, and replace tracebacks with one-line errors.
- **Benefit:** `exec` behaves like the command it wraps.
- **Effort:** M
- **Files:** `src/token_cutter/cli.py`, `tests/test_cli.py`

#### 9. Remove the slow regex
- **Problem:** P1.
- **Solution:** Replace it with `line.rstrip(" \t")`.
- **Benefit:** Linear time, simpler code.
- **Effort:** S
- **Files:** `src/token_cutter/core.py`, `tests/test_core.py`

#### 10. Use one implementation for batch and streaming
- **Problem:** B5, B7, B8 and the duplicate Python logic.
- **Solution:** Move per-line logic into one small class used by both. In tool output, keep only the final state of a `\r` progress line. Count tokens from total characters. Do not treat a backtick line with more backticks after it as a fence.
- **Benefit:** Each fix is made once, and progress bars shrink.
- **Effort:** M
- **Files:** `src/token_cutter/core.py`, `tests/test_core.py`

#### 11. Report savings honestly
- **Problem:** Character savings are often mistaken for token savings.
- **Solution:** Keep the simple estimate, but label it clearly, publish the table from section 4, and show a `tiktoken` example. Do not build a more complex estimator.
- **Benefit:** Users can judge whether the tool helps them.
- **Effort:** S
- **Files:** `README.md`, `src/token_cutter/core.py` (docstring)

#### 12. Add CI
- **Problem:** Nothing runs the tests automatically.
- **Solution:** One GitHub Actions workflow running the tests on Python 3.9 and 3.14.
- **Benefit:** Regressions are caught before merge.
- **Effort:** S
- **Files:** `.github/workflows/tests.yml` (new)

### Low priority

| # | Problem | Solution | Benefit | Effort | Files |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 13 | Some ANSI codes remain (B6) | Extend the regex to cover `ESC ( B` | Cleaner output | S | `core.py`, both TypeScript copies, `tests/test_core.py` |
| 14 | Unsupported tool-result formats (B9) | Handle the three formats | Wider API support | S | `plugin.py`, `tests/test_plugin.py` |
| 15 | Two TypeScript copies | Ship one file as package data and read it in `init` | One copy to maintain | S | `hooks.py`, `integrations/opencode/`, `pyproject.toml`, `tests/test_hooks.py` |
| 16 | README gaps | Correct the claims and option lists, including fenced code (L5) | Accurate documentation | S | `README.md` |

### Not recommended now

- **Splitting `hooks.py` into a package.** Items 1, 3 and 15 will shrink it first.
- **A word-based token estimator, progress bar, HTTP cache or YAML mode.** They add code without solving a problem found here.

---

## 4. Test results

### Existing suite

48 tests in 0.07 s: 47 passed, 1 skipped. The skipped test needs the console script, which is not installed in `.venv`.

### Token reduction

Measured with `CutConfig.for_tool_output(mode)`, which also strips ANSI. Tokens are real counts from `tiktoken` (`cl100k_base`); `o200k_base` gave similar results, with the largest gap on ANSI text. Claude and Gemini tokenizers were not tested and may differ. Time is the median of 5 runs.

| Sample | Mode | Tokens before → after | **Tokens saved** | Characters saved | Time |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `hooks.py` source | code-safe | 9,873 → 9,870 | **0.0%** | 0.1% | 1.39 ms |
| | aggressive | 9,873 → 8,827 | **10.6%** | 20.5% | 1.43 ms |
| `README.md` | code-safe | 6,121 → 6,112 | **0.1%** | 0.2% | 0.51 ms |
| | aggressive | 6,121 → 5,964 | **2.6%** | 3.3% | 0.65 ms |
| `git log -p -3` | code-safe | 12,093 → 12,092 | **0.0%** | 0.0% | 1.36 ms |
| | aggressive | 12,093 → 11,194 | **7.4%** | 15.2% | 1.55 ms |
| `git log --stat` | code-safe | 1,177 → 1,177 | **0.0%** | 0.3% | 0.15 ms |
| | aggressive | 1,177 → 1,106 | **6.0%** | 19.8% | 0.17 ms |
| `ls -laR src tests` | code-safe | 543 → 542 | **0.2%** | 0.1% | 0.03 ms |
| | aggressive | 543 → 501 | **7.7%** | 5.2% | 0.04 ms |
| `unittest -v` output | code-safe | 813 → 813 | **0.0%** | 0.1% | 0.07 ms |
| | aggressive | 813 → 789 | **3.0%** | 2.2% | 0.09 ms |
| README prose example | code-safe | 37 → 32 | **13.5%** | 11.1% | 0.01 ms |
| | aggressive | 37 → 21 | **43.2%** | 40.5% | 0.01 ms |
| Synthetic coloured test log | code-safe | 3,000 → 1,599 | **46.7%** | 33.8% | 0.32 ms |
| | aggressive | 3,000 → 1,399 | **53.4%** | 41.6% | 0.30 ms |
| Synthetic padded table | code-safe | 2,557 → 2,556 | **0.0%** | 10.2% | 1.14 ms |
| | aggressive | 2,557 → 1,956 | **23.5%** | 76.1% | 1.22 ms |

Modern tokenizers often encode a run of spaces as a single token, so removing spaces saves fewer tokens than characters. The samples are small and come from one repository. Many tools also turn colour off when their output is captured, so the coloured log is a best case.

### Speed

| Test | Result |
| :--- | ---: |
| 10.4 MB log, file mode | 0.32 s |
| 10.4 MB log, `exec` | 0.90 s |
| `hook` call | 31 ms |
| `exec -- true` | 35 ms |

### Is important information preserved?

| Check | Result |
| :--- | :--- |
| All non-whitespace characters kept, 10 samples × 2 modes (ANSI ignored) | Pass |
| Running twice gives the same result, 60,000 random inputs | Pass |
| Batch and streaming agree, no `\r` | Pass |
| Batch and streaming agree, with `\r` | **Fail** (B5) |
| Python indentation, `code-safe` | Pass |
| Python indentation, `aggressive` | **Fail** (by design) |
| Compiler `^` position markers, `aggressive` | **Fail** (by design) |
| Compacted diffs still apply | **Fail**, 1 of 3 (L1) |
| `cat` output matches the file | **Fail** (L2) |
| Joined emoji and Persian text | **Fail** (L3) |

### Reproduce the main findings

```bash
export PYTHONPATH=src
python3 -m unittest discover -s tests

# H1: prints True, meaning the command would be wrapped
python3 -c "from token_cutter.hooks import should_wrap_command as s; print(s('(rm -rf x)'))"

# L1: the whitespace change disappears
python3 -c "from token_cutter import cut; print(repr(cut('@@ -1 +1 @@\n-foo  \n+foo')))"

# B2: prints 241 instead of 143
python3 -m token_cutter exec -- sh -c 'kill -TERM $$'; echo $?

# P1: takes about 3 seconds
time python3 -c "from token_cutter import cut; cut('a' + ' ' * 40000 + 'b')"
```

---

## 5. Implementation checklist

Write a failing test first for each item, and run the full suite after each step.

**Decisions needed**
- [ ] Approve this plan, or choose which items to do
- [ ] Approve wrapping only known-safe commands (item 1)
- [ ] Decide what to do with the three earlier analysis files (section 2.7)

**Phase 1: hook safety**
- [ ] 1. Wrap only known-safe commands
- [ ] 2. Correct Copilot, Claude Code and Cursor formats
- [ ] 3. Keep other hooks during `init`
- [ ] 5. Make `update` safe
- [ ] Check each changed integration in the real agent

**Phase 2: preserve information**
- [ ] 4. Preserve diffs exactly, tested with `git apply --check`
- [ ] 6. Keep zero-width joiners
- [ ] 7. Make `--in-place` conservative

**Phase 3: robustness**
- [ ] 8. Fix `exec` bytes, exit codes, pipes and error messages
- [ ] 9. Remove the slow regex
- [ ] 10. Share one implementation between batch and streaming
- [ ] 12. Add CI

**Phase 4: documentation and cleanup**
- [ ] 11. Report savings honestly
- [ ] 16. Correct the README
- [ ] 13–15. Remaining low-priority items

**Done when**
- [ ] All existing and new tests pass on Python 3.9 and 3.14
- [ ] Every failure in section 4 is fixed or documented as intended
- [ ] README claims match tested behaviour

## References

- [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- [GitHub Copilot hooks](https://docs.github.com/en/copilot/reference/hooks-configuration)
- [Cursor hooks](https://cursor.com/docs/hooks) (redirected to `docs.grok.com` when checked)
- [Gemini CLI hooks](https://geminicli.com/docs/hooks/reference/); the current `tool_input` format matches
