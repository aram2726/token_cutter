# Token Cutter: Improvement Notes

Short summary of [IMPROVEMENT_PLAN.md](IMPROVEMENT_PLAN.md). Status: awaiting approval.

## Findings
- Core engine is solid: 47 tests pass, 1 skipped, fast.
- Agent hooks are the main risk (H1–H8).
- Default `code-safe` mode saves ~0% of tokens on typical content; big savings only from ANSI output or `aggressive` (which breaks indentation).

## Plan (in order)

**Phase 1: Hook safety**
1. Wrap only known-safe commands (allowlist, not blocklist).
2. Fix hook formats: Copilot `modifiedArgs`, Claude `PostToolUse` nesting, Cursor `preToolUse`.
3. `init` keeps other users' hooks.
4. `update` pulls only if the repo is token-cutter's own.

**Phase 2: Keep information**
5. Preserve diffs exactly (`git apply --check` must pass).
6. Keep zero-width joiners (U+200C/U+200D).
7. Make `--in-place` conservative (keep line endings, 2 blank lines).

**Phase 3: Robustness**
8. `exec`: raw bytes, exit code 128+signal, closed pipes, one-line errors.
9. Replace the quadratic trailing-space regex.
10. One implementation shared by batch and streaming.
11. Add CI (Python 3.9 and 3.14).

**Phase 4: Docs and cleanup**
12. Report savings honestly (label as estimate).
13. Extend ANSI regex (`ESC ( B`).
14. Handle `role: "function"`, Gemini `functionResponse`, OpenAI Responses `input`.
15. Ship one TypeScript copy instead of two.
16. Fix README claims.

## Not doing now
- Splitting `hooks.py` into a package.
- Word-based token estimator, progress bar, HTTP cache, YAML mode.

## Corrections to earlier analysis files
- Markdown hard breaks: not a bug.
- Nested message content: already works.
- `.gitignore`: already exists.
- Savings: usually lower than the earlier files claimed.
