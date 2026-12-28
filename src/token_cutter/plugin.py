"""Plugin, middleware, and framework hook integrations for token_cutter."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import wraps
import inspect
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

from .core import (
    CutConfig,
    CutResult,
    Mode,
    TokenCounter,
    cut_file,
    cut_with_stats,
    estimate_tokens,
)

F = TypeVar("F", bound=Callable[..., Any])

_TEXT_BLOCK_TYPES = frozenset({"text", "input_text", "output_text"})


@dataclass
class SessionStats:
    """Cumulative compaction statistics across a plugin session."""

    calls: int = 0
    original_chars: int = 0
    compacted_chars: int = 0
    estimated_tokens_before: int = 0
    estimated_tokens_after: int = 0

    def record(self, result: CutResult) -> None:
        self.calls += 1
        self.original_chars += result.original_chars
        self.compacted_chars += result.compacted_chars
        self.estimated_tokens_before += result.estimated_tokens_before
        self.estimated_tokens_after += result.estimated_tokens_after

    def reset(self) -> None:
        self.calls = 0
        self.original_chars = 0
        self.compacted_chars = 0
        self.estimated_tokens_before = 0
        self.estimated_tokens_after = 0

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


@runtime_checkable
class TextPlugin(Protocol):
    """Protocol implemented by text/LLM compaction plugins."""

    name: str
    enabled: bool

    def process_text(self, text: str) -> str: ...
    def process_prompt(self, prompt: str) -> str: ...
    def process_messages(
        self, messages: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]: ...
    def process_tool_output(self, output: Any) -> Any: ...


class TokenCutterPlugin:
    """Plugin that strips redundant whitespace from prompts, messages, files, and tool outputs.

    Can be used directly, chained in a ``PluginPipeline``, applied as a decorator
    (``@plugin.wrap_tool``, ``@plugin.wrap_llm``), or attached as duck-typed
    ``before_model_callback`` / ``after_tool_callback`` hooks in agent frameworks.
    """

    name: str = "token_cutter"

    def __init__(
        self,
        *,
        mode: Mode | str = Mode.CODE_SAFE,
        config: CutConfig | None = None,
        prompt_config: CutConfig | None = None,
        tool_output_config: CutConfig | None = None,
        enabled: bool = True,
        compact_user_messages: bool = False,
        compact_system_messages: bool = False,
        compact_assistant_messages: bool = False,
        compact_tool_messages: bool = True,
        token_counter: TokenCounter = estimate_tokens,
    ) -> None:
        base = config if config is not None else CutConfig.for_mode(mode)
        self.config: CutConfig = base
        self.prompt_config: CutConfig = (
            prompt_config if prompt_config is not None else base
        )
        self.tool_output_config: CutConfig = (
            tool_output_config
            if tool_output_config is not None
            else replace(base, strip_ansi=True)
        )
        self.enabled: bool = enabled
        self.compact_user_messages: bool = compact_user_messages
        self.compact_system_messages: bool = compact_system_messages
        self.compact_assistant_messages: bool = compact_assistant_messages
        self.compact_tool_messages: bool = compact_tool_messages
        self.token_counter: TokenCounter = token_counter
        self.stats: SessionStats = SessionStats()

    def __call__(self, text: str) -> str:
        """Allow using the plugin directly as a ``Callable[[str], str]``."""
        return self.process_text(text)

    def reset_stats(self) -> None:
        self.stats.reset()

    def _apply(self, text: str, cfg: CutConfig) -> str:
        if not self.enabled or not text:
            return text
        result = cut_with_stats(text, config=cfg, token_counter=self.token_counter)
        self.stats.record(result)
        return result.text

    def process_text(self, text: str, *, config: CutConfig | None = None) -> str:
        """Compact arbitrary text using the default (or overridden) config."""
        return self._apply(text, config or self.config)

    def process_prompt(self, prompt: str, *, config: CutConfig | None = None) -> str:
        """Compact a prompt string before sending it to an LLM."""
        return self._apply(prompt, config or self.prompt_config)

    def process_file(
        self,
        path: str | Path,
        *,
        in_place: bool = False,
        encoding: str = "utf-8",
        config: CutConfig | None = None,
    ) -> CutResult:
        """Compact a file's contents and record stats."""
        cfg = config or self.config
        if not self.enabled:
            original = Path(path).read_text(encoding=encoding)
            tokens = self.token_counter(original)
            return CutResult(
                text=original,
                original_chars=len(original),
                compacted_chars=len(original),
                estimated_tokens_before=tokens,
                estimated_tokens_after=tokens,
            )
        result = cut_file(
            path,
            config=cfg,
            in_place=in_place,
            encoding=encoding,
            token_counter=self.token_counter,
        )
        self.stats.record(result)
        return result

    def process_tool_output(
        self,
        output: Any,
        *,
        config: CutConfig | None = None,
    ) -> Any:
        """Compact a tool output (string, list, tuple, or nested dict values)."""
        if not self.enabled:
            return output
        cfg = config or self.tool_output_config
        return self._compact_value(output, cfg)

    def _compact_value(self, value: Any, cfg: CutConfig) -> Any:
        if isinstance(value, str):
            return self._apply(value, cfg)
        if isinstance(value, list):
            return [self._compact_value(item, cfg) for item in value]
        if isinstance(value, tuple):
            return tuple(self._compact_value(item, cfg) for item in value)
        if isinstance(value, Mapping):
            return {k: self._compact_value(v, cfg) for k, v in value.items()}
        return value

    def _should_compact_role(self, role: str) -> bool:
        normalized = role.lower()
        if normalized == "tool":
            return self.compact_tool_messages
        if normalized in ("system", "developer"):
            return self.compact_system_messages
        if normalized in ("assistant", "model"):
            return self.compact_assistant_messages
        return self.compact_user_messages

    def _compact_content_block(
        self,
        block: Any,
        cfg: CutConfig,
        *,
        compact_text: bool = True,
    ) -> Any:
        if isinstance(block, str):
            return self._apply(block, cfg) if compact_text else block
        if not isinstance(block, Mapping):
            return block

        new_block = dict(block)
        block_type = new_block.get("type")

        if (
            block_type in _TEXT_BLOCK_TYPES
            and isinstance(new_block.get("text"), str)
        ):
            if compact_text:
                new_block["text"] = self._apply(new_block["text"], cfg)
        elif block_type is None and isinstance(new_block.get("text"), str):
            # Gemini-style part dict: {"text": "..."}
            if compact_text:
                new_block["text"] = self._apply(new_block["text"], cfg)
        elif (
            block_type == "tool_result"
            and "content" in new_block
            and self.compact_tool_messages
        ):
            tool_cfg = self.tool_output_config
            if isinstance(new_block["content"], str):
                new_block["content"] = self._apply(new_block["content"], tool_cfg)
            elif isinstance(new_block["content"], list):
                new_block["content"] = [
                    self._compact_content_block(item, tool_cfg, compact_text=True)
                    for item in new_block["content"]
                ]
        return new_block

    def process_messages(
        self,
        messages: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Compact a list of OpenAI, Anthropic, LiteLLM, or Gemini message dicts.

        By default, only tool messages and ``tool_result`` blocks are compacted so
        user, system, and assistant inputs are never mutated silently under the hood.
        Set ``compact_user_messages``, ``compact_system_messages``, or
        ``compact_assistant_messages`` to ``True`` to opt in.
        """
        result: list[dict[str, Any]] = []
        for message in messages:
            msg = dict(message)
            if not self.enabled:
                result.append(msg)
                continue

            role = str(msg.get("role", "")).lower()
            compact_text = self._should_compact_role(role)
            cfg = self.tool_output_config if role == "tool" else self.prompt_config

            if "content" in msg:
                content = msg["content"]
                if isinstance(content, str):
                    if compact_text:
                        msg["content"] = self._apply(content, cfg)
                elif isinstance(content, list):
                    msg["content"] = [
                        self._compact_content_block(
                            block, cfg, compact_text=compact_text
                        )
                        for block in content
                    ]

            if "parts" in msg and isinstance(msg["parts"], list):
                msg["parts"] = [
                    self._compact_content_block(part, cfg, compact_text=compact_text)
                    for part in msg["parts"]
                ]

            result.append(msg)
        return result

    def wrap_tool(
        self,
        func: F | None = None,
        *,
        config: CutConfig | None = None,
    ) -> Any:
        """Decorator that compacts a sync or async tool function's return value."""

        def decorator(fn: F) -> F:
            if inspect.iscoroutinefunction(fn):

                @wraps(fn)
                async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                    output = await fn(*args, **kwargs)
                    return self.process_tool_output(output, config=config)

                return async_wrapper  # type: ignore[return-value]

            @wraps(fn)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                output = fn(*args, **kwargs)
                return self.process_tool_output(output, config=config)

            return sync_wrapper  # type: ignore[return-value]

        if func is not None:
            return decorator(func)
        return decorator

    def compact_llm_kwargs(self, kwargs: Mapping[str, Any]) -> dict[str, Any]:
        """Return a copy of LLM call kwargs with enabled fields compacted."""
        updated = dict(kwargs)
        if not self.enabled:
            return updated

        if self.compact_user_messages:
            for str_key in ("prompt", "input"):
                if str_key in updated and isinstance(updated[str_key], str):
                    updated[str_key] = self.process_prompt(updated[str_key])

        if self.compact_system_messages:
            for sys_key in ("system", "system_instruction"):
                if sys_key in updated and isinstance(updated[sys_key], str):
                    updated[sys_key] = self.process_prompt(updated[sys_key])

        for msg_key in ("messages", "contents"):
            if msg_key not in updated:
                continue
            val = updated[msg_key]
            if isinstance(val, str):
                if self.compact_user_messages:
                    updated[msg_key] = self.process_prompt(val)
            elif isinstance(val, list) and all(isinstance(x, Mapping) for x in val):
                updated[msg_key] = self.process_messages(val)
            elif isinstance(val, list) and all(isinstance(x, str) for x in val):
                if self.compact_user_messages:
                    updated[msg_key] = [self.process_prompt(x) for x in val]

        return updated

    def wrap_llm(self, func: F) -> F:
        """Decorator that compacts prompts/messages passed to a sync or async LLM function."""
        sig = inspect.signature(func)

        def transform_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[tuple[Any, ...], dict[str, Any]]:
            if not self.enabled:
                return args, kwargs
            try:
                bound = sig.bind(*args, **kwargs)
            except TypeError:
                return args, self.compact_llm_kwargs(kwargs)

            compacted = self.compact_llm_kwargs(bound.arguments)
            for key, value in compacted.items():
                bound.arguments[key] = value
            return bound.args, bound.kwargs

        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                new_args, new_kwargs = transform_call(args, kwargs)
                return await func(*new_args, **new_kwargs)

            return async_wrapper  # type: ignore[return-value]

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            new_args, new_kwargs = transform_call(args, kwargs)
            return func(*new_args, **new_kwargs)

        return sync_wrapper  # type: ignore[return-value]

    def wrap_chat_completions(self, create_fn: F) -> F:
        """Wrap an OpenAI/Anthropic/LiteLLM ``create`` callable to compact inputs."""
        return self.wrap_llm(create_fn)

    # ---- Framework-compatible hooks (e.g., Google ADK BasePlugin / callbacks) ----

    def before_model_callback(
        self,
        callback_context: Any,
        llm_request: Any,
    ) -> None:
        """Duck-typed ``before_model_callback`` compatible with Google ADK agents/plugins.

        Compacts text parts in ``llm_request.contents`` and ``llm_request.config.system_instruction``
        in place and returns ``None`` so the model call proceeds normally.
        """
        del callback_context
        if not self.enabled or llm_request is None:
            return None

        contents = getattr(llm_request, "contents", None)
        if isinstance(contents, list):
            for content in contents:
                parts = getattr(content, "parts", None)
                if not isinstance(parts, list):
                    continue
                role = str(getattr(content, "role", "")).lower()
                if not self._should_compact_role(role):
                    continue
                cfg = self.tool_output_config if role == "tool" else self.prompt_config
                for part in parts:
                    text = getattr(part, "text", None)
                    if isinstance(text, str):
                        part.text = self._apply(text, cfg)

        req_config = getattr(llm_request, "config", None)
        if req_config is not None and self.compact_system_messages:
            sys_inst = getattr(req_config, "system_instruction", None)
            if isinstance(sys_inst, str):
                req_config.system_instruction = self.process_prompt(sys_inst)
            elif hasattr(sys_inst, "parts") and isinstance(sys_inst.parts, list):
                for part in sys_inst.parts:
                    text = getattr(part, "text", None)
                    if isinstance(text, str):
                        part.text = self.process_prompt(text)

        return None

    def after_tool_callback(
        self,
        tool: Any,
        args: Mapping[str, Any],
        tool_context: Any,
        tool_response: Any,
    ) -> Any:
        """Duck-typed ``after_tool_callback`` compatible with Google ADK agents/plugins."""
        del tool, args, tool_context
        return self.process_tool_output(tool_response)


class PluginPipeline:
    """Compose multiple ``TextPlugin`` instances sequentially."""

    def __init__(self, plugins: Sequence[TextPlugin] = ()) -> None:
        self._plugins: list[TextPlugin] = list(plugins)

    @property
    def plugins(self) -> tuple[TextPlugin, ...]:
        return tuple(self._plugins)

    def register(self, plugin: TextPlugin) -> None:
        self._plugins.append(plugin)

    def unregister(self, name: str) -> bool:
        before = len(self._plugins)
        self._plugins = [p for p in self._plugins if p.name != name]
        return len(self._plugins) < before

    def process_text(self, text: str) -> str:
        result = text
        for plugin in self._plugins:
            if plugin.enabled:
                result = plugin.process_text(result)
        return result

    def process_prompt(self, prompt: str) -> str:
        result = prompt
        for plugin in self._plugins:
            if plugin.enabled:
                result = plugin.process_prompt(result)
        return result

    def process_messages(
        self, messages: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        result = [dict(m) for m in messages]
        for plugin in self._plugins:
            if plugin.enabled:
                result = plugin.process_messages(result)
        return result

    def process_tool_output(self, output: Any) -> Any:
        result = output
        for plugin in self._plugins:
            if plugin.enabled:
                result = plugin.process_tool_output(result)
        return result
