"""Checks the saved real stream-json fixtures have the exact fields orch will rely on. No real CLI calls."""

import json
from pathlib import Path

import pytest

STREAM_DIR = Path(__file__).resolve().parent / "fixtures" / "stream"
FIXTURES = ("claude_tool.jsonl", "claude_schema.jsonl", "agy_tool.jsonl", "agy_schema.jsonl")


def load_lines(name: str) -> list[dict]:
    raw = (STREAM_DIR / name).read_text(encoding="utf-8")
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


@pytest.mark.parametrize("name", FIXTURES)
def test_stream_fixtures_are_valid_ndjson_and_sanitized(name):
    raw = (STREAM_DIR / name).read_text(encoding="utf-8")
    low = raw.lower()
    for forbidden in ("aidil", "everine", "credential_expires_at", "c:\\users", "c:/users", "projects\\orch", "projects/orch"):
        assert forbidden not in low, f"{forbidden!r} found in {name}"
    objs = load_lines(name)
    assert len(objs) >= 2 and all(isinstance(o, dict) for o in objs)


def test_claude_stream_tool_fields():
    objs = load_lines("claude_tool.jsonl")
    assert objs[0]["type"] == "system" and objs[0]["subtype"] == "init"
    assert isinstance(objs[0]["session_id"], str) and objs[0]["session_id"]

    tool_blocks = [
        b
        for o in objs
        if o.get("type") == "assistant"
        for b in (o.get("message") or {}).get("content", [])
        if b.get("type") == "tool_use"
    ]
    assert len(tool_blocks) == 1
    assert tool_blocks[0]["name"] == "Read"
    assert tool_blocks[0]["input"]["file_path"].endswith("pyproject.toml")

    text_blocks = [
        b
        for o in objs
        if o.get("type") == "assistant"
        for b in (o.get("message") or {}).get("content", [])
        if b.get("type") == "text"
    ]
    assert any(b["text"].strip() == "orch" for b in text_blocks)

    assert any(o.get("type") == "rate_limit_event" for o in objs)  # normal turn event; must never trigger M10

    res = objs[-1]
    assert res["type"] == "result" and res["subtype"] == "success" and res["is_error"] is False
    assert res["result"].strip() == "orch"
    assert res["session_id"] == objs[0]["session_id"]
    assert isinstance(res["duration_ms"], int)
    assert isinstance(res["modelUsage"], dict) and res["modelUsage"]
    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        assert isinstance(res["usage"][key], int)


def test_claude_stream_schema_fields():
    objs = load_lines("claude_schema.jsonl")
    tool_names = [
        b["name"]
        for o in objs
        if o.get("type") == "assistant"
        for b in (o.get("message") or {}).get("content", [])
        if b.get("type") == "tool_use"
    ]
    assert tool_names == ["Read", "StructuredOutput"]

    res = objs[-1]
    assert res["type"] == "result" and res["subtype"] == "success" and res["is_error"] is False
    assert res["structured_output"] == {"name": "orch"}
    assert isinstance(res["session_id"], str) and res["session_id"]


def test_agy_stream_tool_fields():
    objs = load_lines("agy_tool.jsonl")
    assert objs[0]["event"] == "init"
    assert isinstance(objs[0]["conversation_id"], str) and objs[0]["conversation_id"]

    tool_updates = [
        o["step_update"]
        for o in objs
        if o.get("event") == "step_update" and (o.get("step_update") or {}).get("step_type") == "tool"
    ]
    assert [u["state"] for u in tool_updates] == ["ACTIVE", "DONE"]
    assert tool_updates[0]["tool_name"] == "read_file"
    assert tool_updates[0]["tool_info"]["name"] == "read_file"
    assert tool_updates[0]["tool_info"]["parameters"]["Path"].endswith("pyproject.toml")

    text_deltas = [
        o["step_update"]["text_delta"]
        for o in objs
        if o.get("event") == "step_update"
        and (o.get("step_update") or {}).get("step_type") == "agent_response"
        and "text_delta" in o["step_update"]
    ]
    assert "".join(text_deltas).strip() == "orch"

    assert objs[-1]["event"] == "result"
    res = objs[-1]["result"]
    assert res["status"] == "SUCCESS"
    assert res["response"].strip() == "orch"
    assert res["conversation_id"] == objs[0]["conversation_id"]
    assert isinstance(res["duration_seconds"], float)
    for key in ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens"):
        assert isinstance(res["usage"][key], int)


def test_agy_stream_schema_fields():
    objs = load_lines("agy_schema.jsonl")
    assert objs[0]["event"] == "init"
    assert isinstance(objs[0]["init"]["json_schema"], dict)

    active_tools = [
        o["step_update"]
        for o in objs
        if o.get("event") == "step_update"
        and (o.get("step_update") or {}).get("step_type") == "tool"
        and (o.get("step_update") or {}).get("state") == "ACTIVE"
    ]
    assert len(active_tools) == 1 and active_tools[0]["tool_name"] == "read_file"

    assert objs[-1]["event"] == "result"
    res = objs[-1]["result"]
    assert res["status"] == "SUCCESS"
    assert res["structured_output"] == {"name": "orch"}
    assert isinstance(res["conversation_id"], str) and res["conversation_id"]
