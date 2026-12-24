"""Unit tests for token_cutter.plugin."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest

from token_cutter.core import CutConfig, Mode
from token_cutter.plugin import PluginPipeline, TextPlugin, TokenCutterPlugin


class TestTokenCutterPlugin(unittest.TestCase):
    def test_protocol_and_callable(self) -> None:
        plugin = TokenCutterPlugin(mode=Mode.AGGRESSIVE)
        self.assertIsInstance(plugin, TextPlugin)
        self.assertEqual(plugin("  hello    world  \n\n\n  bye  "), "hello world\nbye")
        self.assertEqual(plugin.stats.calls, 1)
        self.assertGreater(plugin.stats.chars_saved, 0)

        plugin.reset_stats()
        self.assertEqual(plugin.stats.calls, 0)

    def test_disabled_plugin_is_noop(self) -> None:
        plugin = TokenCutterPlugin(mode=Mode.AGGRESSIVE, enabled=False)
        raw = "  hello    world  \n\n\n"
        self.assertEqual(plugin.process_prompt(raw), raw)
        self.assertEqual(plugin.process_tool_output({"a": raw}), {"a": raw})
        self.assertEqual(plugin.stats.calls, 0)

    def test_process_messages_openai_anthropic_gemini(self) -> None:
        plugin = TokenCutterPlugin(
            prompt_config=CutConfig.for_mode(Mode.AGGRESSIVE),
            tool_output_config=CutConfig.for_tool_output(Mode.CODE_SAFE),
        )
        messages = [
            {"role": "system", "content": "  You   are   helpful.   "},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "  Explain    this   "},
                    {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
                ],
            },
            {
                "role": "tool",
                "content": "\x1b[32m    indented\x1b[0m   \n\n\n\n    line2   ",
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "1",
                        "content": "\x1b[31merror   \x1b[0m\n\n\n    detail  ",
                    }
                ],
            },
            {
                "role": "model",
                "parts": [{"text": "   Gemini    part   "}],
            },
        ]

        compacted = plugin.process_messages(messages)

        self.assertEqual(compacted[0]["content"], "You are helpful.")
        self.assertEqual(compacted[1]["content"][0]["text"], "Explain this")
        self.assertEqual(
            compacted[1]["content"][1],
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
        )
        # Tool role preserves indentation & strips ANSI via tool_output_config
        self.assertEqual(compacted[2]["content"], "    indented\n\n    line2")
        self.assertEqual(
            compacted[3]["content"][0]["content"],
            "error\n\n    detail",
        )
        self.assertEqual(compacted[4]["parts"][0]["text"], "Gemini part")
        # Original input was not mutated
        self.assertEqual(messages[0]["content"], "  You   are   helpful.   ")

    def test_skip_system_and_tool_messages_when_configured(self) -> None:
        plugin = TokenCutterPlugin(
            mode=Mode.AGGRESSIVE,
            compact_system_messages=False,
            compact_tool_messages=False,
        )
        messages = [
            {"role": "system", "content": "  keep   me  "},
            {"role": "tool", "content": "  keep   tool  "},
            {"role": "user", "content": "  trim   user  "},
        ]
        compacted = plugin.process_messages(messages)
        self.assertEqual(compacted[0]["content"], "  keep   me  ")
        self.assertEqual(compacted[1]["content"], "  keep   tool  ")
        self.assertEqual(compacted[2]["content"], "trim user")

    def test_wrap_tool_sync_and_async(self) -> None:
        plugin = TokenCutterPlugin(mode=Mode.CODE_SAFE)

        @plugin.wrap_tool
        def run_check() -> dict[str, object]:
            return {
                "stdout": "\x1b[32mok   \x1b[0m\n\n\n    detail  ",
                "exit_code": 0,
                "lines": ["a   ", "  b  "],
            }

        @plugin.wrap_tool(config=CutConfig.for_mode(Mode.AGGRESSIVE))
        async def async_fetch() -> str:
            return "  hello    from   async   \n\n\n  done "

        sync_out = run_check()
        self.assertEqual(sync_out["stdout"], "ok\n\n    detail")
        self.assertEqual(sync_out["exit_code"], 0)
        self.assertEqual(sync_out["lines"], ["a", "  b"])

        async_out = asyncio.run(async_fetch())
        self.assertEqual(async_out, "hello from async\ndone")

    def test_wrap_llm_sync_and_async(self) -> None:
        plugin = TokenCutterPlugin(mode=Mode.AGGRESSIVE)

        @plugin.wrap_llm
        def call_model(prompt: str, *, system: str = "") -> tuple[str, str]:
            return prompt, system

        @plugin.wrap_chat_completions
        async def create_completion(*, messages: list[dict[str, str]]) -> list[dict[str, str]]:
            return messages

        p, s = call_model("  hi   there  ", system="  be   brief  ")
        self.assertEqual((p, s), ("hi there", "be brief"))

        msgs = asyncio.run(
            create_completion(messages=[{"role": "user", "content": "  foo    bar  "}])
        )
        self.assertEqual(msgs[0]["content"], "foo bar")

    def test_adk_style_callbacks(self) -> None:
        plugin = TokenCutterPlugin(mode=Mode.AGGRESSIVE)
        llm_request = SimpleNamespace(
            contents=[
                SimpleNamespace(
                    role="user",
                    parts=[SimpleNamespace(text="  Hello    ADK   ")],
                ),
                SimpleNamespace(
                    role="tool",
                    parts=[SimpleNamespace(text="\x1b[33m  tool   out \x1b[0m")],
                ),
            ],
            config=SimpleNamespace(system_instruction="  Sys   prompt  "),
        )

        ret = plugin.before_model_callback(None, llm_request)
        self.assertIsNone(ret)
        self.assertEqual(llm_request.contents[0].parts[0].text, "Hello ADK")
        self.assertEqual(llm_request.contents[1].parts[0].text, "tool out")
        self.assertEqual(llm_request.config.system_instruction, "Sys prompt")

        tool_out = plugin.after_tool_callback(
            tool=None,
            args={},
            tool_context=None,
            tool_response={"result": "\x1b[31m  err   msg \x1b[0m"},
        )
        self.assertEqual(tool_out, {"result": "err msg"})

    def test_plugin_pipeline(self) -> None:
        class UpperPlugin:
            name = "upper"
            enabled = True

            def process_text(self, text: str) -> str:
                return text.upper()

            def process_prompt(self, prompt: str) -> str:
                return prompt.upper()

            def process_messages(self, messages):
                return [{**m, "content": m["content"].upper()} for m in messages]

            def process_tool_output(self, output):
                return output.upper() if isinstance(output, str) else output

        pipeline = PluginPipeline([TokenCutterPlugin(mode=Mode.AGGRESSIVE)])
        pipeline.register(UpperPlugin())

        self.assertEqual(pipeline.process_text("  hello   world "), "HELLO WORLD")
        self.assertEqual(pipeline.process_prompt("  hi   there "), "HI THERE")
        self.assertEqual(
            pipeline.process_messages([{"role": "user", "content": "  a   b "}])[0]["content"],
            "A B",
        )
        self.assertEqual(pipeline.process_tool_output("  x   y "), "X Y")

        self.assertTrue(pipeline.unregister("upper"))
        self.assertFalse(pipeline.unregister("missing"))
        self.assertEqual(pipeline.process_text("  hello   world "), "hello world")


if __name__ == "__main__":
    unittest.main()
