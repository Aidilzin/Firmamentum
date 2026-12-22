"""Read the stream-json output of the two CLIs: what the agent is doing, and the final result event.

claude (`-p --output-format stream-json --verbose`) writes one object per line with a "type"; agy writes objects with an
"event". The field names used here are locked against real samples by tests/test_stream_fixtures.py. Tool results (claude's
"user" lines, agy's `tool_info.output`) are never read."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Iterator, Literal

from .base import AgentRequest, AgentStreamEvent

Agent = Literal["claude", "agy"]

TARGET_CHARS = 200
SNIPPET_CHARS = 200
NOTICE_CHARS = 2000  # a whole rate limit report fits
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_CLAUDE_TARGETS = {  # tool name -> the input field that says what it works on
    "Read": "file_path", "Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path",
    "Grep": "pattern", "Glob": "pattern", "Bash": "command",
}  # fmt: skip
_PATH_FIELDS = {"file_path", "notebook_path", "Path"}
_HIDDEN_TOOLS = {"StructuredOutput"}  # how claude returns --json-schema output; not something it did
_AGY_TOOLS = {"read_file": ("Read", "Path")}  # only names seen in real samples; others show as they are, with no target


def _object(line: str) -> dict | None:
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def final_result(agent: Agent, stdout: str) -> tuple[dict | None, bool]:
    """(the final result, whether `stdout` is a stream). The result has the shape `--output-format json` gave, and that form
    (one JSON object for the whole output) is still read."""
    key = "type" if agent == "claude" else "event"
    streamed = False
    for line in reversed(stdout.split("\n")):  # not splitlines(): U+2028 may sit inside a JSON string
        obj = _object(line) if line.strip() else None
        if obj is None or key not in obj:
            continue
        streamed = True
        if obj[key] != "result":
            continue
        if agent == "claude":
            return obj, True
        result = obj.get("result")
        return (result if isinstance(result, dict) else None), True
    return (None, True) if streamed else (_object(stdout), False)


def _short_path(value: str, cwd: Path) -> str:
    """Relative to the agent's directory when it is inside it."""
    if not os.path.isabs(value):
        return value.replace("\\", "/")
    try:
        relative = os.path.relpath(value, cwd)
    except ValueError:  # another drive
        return value
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return value
    return relative.replace("\\", "/")


def _count(usage: object, *keys: str) -> int:
    return sum(int(usage.get(k) or 0) for k in keys) if isinstance(usage, dict) else 0


def _notice(text: str) -> AgentStreamEvent:
    """A line for the run log: one line, no control characters, never longer than NOTICE_CHARS."""
    text = _CONTROL.sub(" ", text)
    if len(text) > NOTICE_CHARS:
        text = text[: NOTICE_CHARS - 1] + "…"
    return AgentStreamEvent("notice", text=text)


class StreamListener:
    """Turns each line of one call into events for the request's `on_event`. A line it cannot read is skipped, and an
    `on_event` that raises is ignored: showing progress must never cost the call. (Ctrl-C still gets through.)"""

    def __init__(self, agent: Agent, request: AgentRequest) -> None:
        self.agent = agent
        self.on_event = request.on_event
        self.cwd = request.cwd
        self._agy_steps: set[tuple] = set()  # tool steps already reported

    def line(self, line: str) -> None:
        if self.on_event is None:
            return
        try:
            obj = _object(line)
            if obj is None:
                return
            for event in self._claude(obj) if self.agent == "claude" else self._agy(obj):
                self.on_event(event)
        except Exception:  # noqa: BLE001 - see the class docstring
            pass

    def notice(self, text: str) -> None:
        """Something for the run log rather than the activity view."""
        if self.on_event is None:
            return
        try:
            self.on_event(_notice(text))
        except Exception:  # noqa: BLE001
            pass

    def _tool(self, name: str, params: object, field: str | None) -> AgentStreamEvent:
        value = params.get(field) if field and isinstance(params, dict) else None
        if not isinstance(value, str):
            return AgentStreamEvent("tool_use", tool=name)
        if field in _PATH_FIELDS:  # a long path keeps its end, where the file name is
            value = _short_path(value, self.cwd)
            if len(value) > TARGET_CHARS:
                value = "…" + value[1 - TARGET_CHARS :]
        else:
            value = " ".join(value.split())
            if len(value) > TARGET_CHARS:
                value = value[: TARGET_CHARS - 1] + "…"
        return AgentStreamEvent("tool_use", tool=name, target=value)

    def _claude(self, obj: dict) -> Iterator[AgentStreamEvent]:
        kind = obj.get("type")
        if kind == "assistant":
            for block in obj["message"]["content"]:
                name = str(block.get("name") or "")
                if block.get("type") == "tool_use" and name and name not in _HIDDEN_TOOLS:
                    yield self._tool(name, block.get("input"), _CLAUDE_TARGETS.get(name))
                elif block.get("type") == "text" and block.get("text"):
                    yield AgentStreamEvent("assistant_text", text=str(block["text"])[:SNIPPET_CHARS])
        elif kind == "rate_limit_event":  # sent on every turn; it never starts a cooldown
            info = obj.get("rate_limit_info")
            if not (isinstance(info, dict) and info.get("status") == "allowed"):
                full = json.dumps(info if isinstance(info, dict) else obj, ensure_ascii=False)
                yield _notice(f"claude rate limit status: {full}")
        elif kind == "result":
            tokens = _count(obj.get("usage"), "input_tokens", "output_tokens", "cache_read_input_tokens",
                            "cache_creation_input_tokens")  # fmt: skip
            yield AgentStreamEvent("result", tokens=tokens)

    def _agy(self, obj: dict) -> Iterator[AgentStreamEvent]:
        if obj.get("event") == "step_update":
            step = obj["step_update"]
            if step.get("step_type") == "tool" and step.get("state") == "ACTIVE":
                key = (step.get("conversation_id"), step.get("step_index"))
                if key[1] is not None:
                    if key in self._agy_steps:
                        return
                    self._agy_steps.add(key)
                info = step.get("tool_info") or {}
                raw = str(step.get("tool_name") or info.get("name") or "")
                if raw:
                    name, field = _AGY_TOOLS.get(raw, (raw, None))
                    yield self._tool(name, info.get("parameters"), field)
            elif step.get("step_type") == "agent_response" and step.get("text_delta"):
                yield AgentStreamEvent("assistant_text", text=str(step["text_delta"])[:SNIPPET_CHARS])
        elif obj.get("event") == "result":
            yield AgentStreamEvent("result", tokens=_count(obj["result"].get("usage"), "total_tokens"))
