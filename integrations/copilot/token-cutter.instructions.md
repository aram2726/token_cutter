# Token Cutter Instructions

When running verbose shell commands (such as test suites, diffs, or logs), wrap them with `token-cutter exec -m code-safe -- <command>` so redundant whitespace and ANSI escape codes are stripped before entering context.
