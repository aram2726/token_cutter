"""token_cutter: Remove redundant whitespace from text to reduce LLM token usage."""

__version__ = "0.1.0"

from .core import (
    CutConfig,
    CutResult,
    Mode,
    StreamCompactor,
    TokenCounter,
    cut,
    cut_file,
    cut_with_stats,
    estimate_tokens,
)
from .hooks import (
    SUPPORTED_PLATFORMS,
    handle_hook_payload,
    install_integration,
    should_wrap_command,
    wrap_shell_command,
)
from .plugin import (
    PluginPipeline,
    SessionStats,
    TextPlugin,
    TokenCutterPlugin,
)

__all__ = [
    "CutConfig",
    "CutResult",
    "Mode",
    "PluginPipeline",
    "SUPPORTED_PLATFORMS",
    "SessionStats",
    "StreamCompactor",
    "TextPlugin",
    "TokenCounter",
    "TokenCutterPlugin",
    "__version__",
    "cut",
    "cut_file",
    "cut_with_stats",
    "estimate_tokens",
    "handle_hook_payload",
    "install_integration",
    "should_wrap_command",
    "wrap_shell_command",
]
