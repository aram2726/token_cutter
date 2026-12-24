// OpenCode v2 plugin for token_cutter
// Drop into .opencode/plugins/token-cutter.ts (project) or ~/.config/opencode/plugins/token-cutter.ts (global).
// Override mode via env var: TOKEN_CUTTER_MODE=code-safe | aggressive

const ANSI_RE = /\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])/g;
const UNICODE_SPACES_RE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g;
const ZERO_WIDTH_RE = /[\u200b\u200c\u200d\u2060\ufeff]/g;
const TRAILING_WS_RE = /[ \t]+$/g;
const INLINE_WS_RE = /[ \t]{2,}/g;
const DIFF_HUNK_RE = /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/;
const FILE_READ_TOOLS = new Set(["read", "read_file", "view_file", "edit", "write"]);

export function cutWhitespace(text: string, mode: string, stripAnsi: boolean): string {
  if (!text) return text;
  let s = text.replace(/\r\n?/g, "\n");
  if (stripAnsi) s = s.replace(ANSI_RE, "");
  s = s.replace(ZERO_WIDTH_RE, "").replace(UNICODE_SPACES_RE, " ");

  const aggressive = mode === "aggressive";
  const maxBlank = aggressive ? 0 : 1;
  const out: string[] = [];
  let blankCount = 0;
  let inDiffHunk = false;

  for (const raw of s.split("\n")) {
    if (!aggressive) {
      if (DIFF_HUNK_RE.test(raw)) {
        inDiffHunk = true;
      } else if (inDiffHunk && raw && ![" ", "+", "-", "\\"].includes(raw[0])) {
        inDiffHunk = false;
      }
      if (inDiffHunk && raw === " ") {
        blankCount = 0;
        out.push(" ");
        continue;
      }
    }

    let line = raw.replace(TRAILING_WS_RE, "");
    if (aggressive) {
      line = line.replace(/^[ \t]+/, "").replace(INLINE_WS_RE, " ");
    }
    if (line.trim() === "") {
      blankCount += 1;
      if (blankCount <= maxBlank) out.push("");
    } else {
      blankCount = 0;
      out.push(line);
    }
  }

  while (out.length > 0 && out[0] === "") out.shift();
  while (out.length > 0 && out[out.length - 1] === "") out.pop();
  return out.join("\n");
}

export default {
  id: "token-cutter",
  async setup(ctx: any) {
    const mode = (process.env.TOKEN_CUTTER_MODE || "code-safe").toLowerCase();

    if (ctx?.tool?.hook) {
      await ctx.tool.hook("execute.after", async (event: any) => {
        const toolName = String(event?.tool || "").toLowerCase();
        if (FILE_READ_TOOLS.has(toolName)) return;
        const res = event?.result;
        if (!res || typeof res !== "object") return;

        if (typeof res.output === "string") {
          res.output = cutWhitespace(res.output, mode, true);
        } else if (res.output && typeof res.output === "object" && typeof res.output.output === "string") {
          res.output.output = cutWhitespace(res.output.output, mode, true);
        }

        if (Array.isArray(res.content)) {
          for (const block of res.content) {
            if (block?.type === "text" && typeof block.text === "string") {
              block.text = cutWhitespace(block.text, mode, true);
            }
          }
        }
      });
    }

    if (ctx?.session?.hook) {
      await ctx.session.hook("context", async (event: any) => {
        if (!Array.isArray(event?.messages)) return;
        for (const msg of event.messages) {
          if (!Array.isArray(msg?.content)) continue;
          for (const part of msg.content) {
            if (!part || typeof part !== "object") continue;
            if (part.type === "text" && typeof part.text === "string") {
              part.text = cutWhitespace(part.text, mode, false);
            } else if (part.type === "tool-result") {
              const toolName = String(part.name || "").toLowerCase();
              if (FILE_READ_TOOLS.has(toolName)) continue;
              if (part.result?.type === "text" && typeof part.result.value === "string") {
                part.result.value = cutWhitespace(part.result.value, mode, true);
              }
            }
          }
        }
      });
    }
  },
};
