from .antigravity import AntigravityAdapter
from .base import AgentAdapter, AgentRequest, AgentResult, ErrorKind
from .claude_code import ClaudeCodeAdapter
from .fake import FakeAdapter

def default_get_adapter(name: str) -> AgentAdapter:
    """The adapter for an agent name (`claude` or `agy`). The shell calls this; tests give it a fake instead."""
    return {"claude": ClaudeCodeAdapter, "agy": AntigravityAdapter}[name]()


__all__ = [
    "default_get_adapter",
    "AgentAdapter",
    "AgentRequest",
    "AgentResult",
    "AntigravityAdapter",
    "ClaudeCodeAdapter",
    "ErrorKind",
    "FakeAdapter",
]
