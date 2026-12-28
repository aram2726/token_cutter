// OpenCode v2 plugin for token_cutter
// Drop into .opencode/plugins/token-cutter.ts (project) or ~/.config/opencode/plugins/token-cutter.ts (global).
// User/system messages are untouched by default (set TOKEN_CUTTER_COMPACT_USER_INPUT=1 to opt in).
// Override mode via env var: TOKEN_CUTTER_MODE=code-safe | markdown | aggressive

const ANSI_RE = /\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])/g;
const UNICODE_SPACES_RE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g;
const ZERO_WIDTH_RE = /[\u200b\u200c\u200d\u2060\ufeff]/g;
const TRAILING_WS_RE = /[ \t]+$/g;
const INLINE_WS_RE = /[ \t]{2,}/g;
const FENCE_RE = /^([ \t]*)(`{3,}|~{3,})(.*)$/;
const DIFF_HUNK_RE = /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/;
const FILE_READ_TOOLS = new Set(["read", "read_file", "view_file", "edit", "write"]);
const TRUTHY = new Set(["1", "true", "yes", "on"]);

export function cutWhitespace(text: string, mode: string, stripAnsi: boolean): string {
  if (!text) return text;
  let s = text.replace(/\r\n?/g, "\n");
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

  for (const raw of s.split("\n")) {
    let isFenceLine = false;
    if (!aggressive) {
      const fenceMatch = FENCE_RE.exec(raw);
      if (fenceMatch) {
        const marker = fenceMatch[2];
        const info = fenceMatch[3].trim();
        if (!inFence) {
          inFence = true;
          fenceChar = marker[0];
          fenceLen = marker.length;
          isFenceLine = true;
        } else if (marker[0] === fenceChar && marker.length >= fenceLen && info === "") {
          inFence = false;
          fenceChar = "";
          fenceLen = 0;
          isFenceLine = true;
        }
      }
      if (!inFence) {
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
    }

    const inProtectedCode = !aggressive && (inFence || isFenceLine);
    const hasMdHardBreak =
      preserveMarkdownBreaks && !inProtectedCode && raw.trim() !== "" && raw.endsWith("  ");

    let line = raw.replace(TRAILING_WS_RE, "");
    if (aggressive) {
      line = line.replace(/^[ \t]+/, "").replace(INLINE_WS_RE, " ");
    }
    if (hasMdHardBreak) {
      line += "  ";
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
    const compactUserInput = TRUTHY.has(
      (process.env.TOKEN_CUTTER_COMPACT_USER_INPUT || "").trim().toLowerCase()
    );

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
          const role = String(msg?.role || "").toLowerCase();
          const allowTextCompaction = role === "tool" || compactUserInput;
          for (const part of msg.content) {
            if (!part || typeof part !== "object") continue;
            if (part.type === "text" && typeof part.text === "string") {
              if (allowTextCompaction) {
                part.text = cutWhitespace(part.text, mode, role === "tool");
              }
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
