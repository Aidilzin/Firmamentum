"""stream-json: the events read from each CLI's lines, the result built from the final event, and where a rate limit may
come from. Real captured samples and hand-made lines; Python stand-ins for the CLIs, never a real agent."""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from orch import budget
from orch.adapters import AgentRequest, AntigravityAdapter, ClaudeCodeAdapter, ErrorKind, antigravity, claude_code
from orch.adapters.process import ProcessOutput
from orch.adapters.stream import NOTICE_CHARS, TARGET_CHARS, StreamListener
from orch.config import load_config
from orch.router import call_role
from test_process_stream import assert_both_dead, family, limits  # noqa: F401  (limits is a fixture)

FIXTURES = Path(__file__).parent / "fixtures" / "stream"
CWD = Path(r"C:\work\demo") if os.name == "nt" else Path("/work/demo")
SECRET = "\x1b[31msk-FAKE-SECRET-1234\x07"
ADAPTERS = {"claude": ClaudeCodeAdapter, "agy": AntigravityAdapter}
windows_paths = pytest.mark.skipif(os.name != "nt", reason="the samples hold Windows paths")


def fixture(name):
    return (FIXTURES / f"{name}.jsonl").read_text(encoding="utf-8")


def events_of(agent, lines, cwd=CWD):
    seen = []
    listener = StreamListener(agent, AgentRequest(prompt="p", cwd=cwd, on_event=seen.append))
    for line in lines:
        listener.line(line if isinstance(line, str) else json.dumps(line))
    return seen


def tools(events):
    return [(e.tool, e.target) for e in events if e.kind == "tool_use"]


def parsed(agent, stdout, stderr="", rc=0):
    out = ProcessOutput(stdout=stdout, stderr=stderr, returncode=rc, elapsed_ms=42)
    return ADAPTERS[agent]().parse_output(out, AgentRequest(prompt="p", cwd=CWD, model="m"))


def stream(*objects):
    return "".join(json.dumps(o) + "\n" for o in objects)


def claude_result(**kw):
    return {"type": "result", "subtype": "success", "is_error": False, "result": "done", **kw}


def said(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def used(name, **params):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": params}]}}


def agy_step(**step):
    return {"event": "step_update", "step_update": step}


# ---------- the real samples ----------


@windows_paths
@pytest.mark.parametrize("name", ["claude_tool", "claude_schema", "agy_tool", "agy_schema"])
def test_a_sample_shows_its_one_tool_call(name):
    events = events_of(name.split("_")[0], fixture(name).split("\n"))
    assert tools(events) == [("Read", "pyproject.toml")]  # not agy's DONE copy, not claude's StructuredOutput
    assert [e.kind for e in events][-1] == "result" and events[-1].tokens > 0
    assert not [e for e in events if e.kind == "notice"]  # every rate_limit_event in them says "allowed"


@pytest.mark.parametrize("name", ["claude_tool", "claude_schema", "agy_tool", "agy_schema"])
def test_a_sample_gives_a_full_result(name):
    agent = name.split("_")[0]
    r = parsed(agent, fixture(name))
    assert r.ok and r.error_kind is ErrorKind.OK and r.text
    assert r.session_id == "00000000-0000-4000-8000-000000000001"
    assert r.input_tokens > 0 and r.output_tokens > 0 and r.total_tokens > 0 and r.duration_ms > 0
    assert r.structured == ({"name": "orch"} if name.endswith("schema") else None)
    assert "usage" in r.raw and "event" not in r.raw  # the final result itself, as --output-format json gave it


# ---------- events ----------


@pytest.mark.parametrize("name, params, target", [
    ("Edit", {"file_path": str(CWD / "src" / "a.py")}, "src/a.py"),
    ("Write", {"file_path": "docs/b.md"}, "docs/b.md"),
    ("Grep", {"pattern": "def  main", "path": "src"}, "def main"),
    ("Glob", {"pattern": "src/**/*.py"}, "src/**/*.py"),
    ("Bash", {"command": "pytest -q\n  -x"}, "pytest -q -x"),
    ("Task", {"prompt": "look around"}, ""),
    ("Read", {}, ""),
])  # fmt: skip
def test_claude_tool_targets(name, params, target):
    assert tools(events_of("claude", [used(name, **params)])) == [(name, target)]


def test_a_path_outside_the_agents_directory_stays_whole(tmp_path):
    outside = str(tmp_path / "other" / "x.py")
    assert tools(events_of("claude", [used("Read", file_path=outside)], cwd=tmp_path / "here")) == [("Read", outside)]


def test_long_targets_are_shortened_and_a_path_keeps_its_end():
    (command,), (path,) = (tools(events_of("claude", [used(n, **p)])) for n, p in (
        ("Bash", {"command": "x" * 900}), ("Read", {"file_path": "a/" * 500 + "name.py"})))  # fmt: skip
    assert len(command[1]) == TARGET_CHARS and command[1].endswith("…")
    assert len(path[1]) == TARGET_CHARS and path[1].startswith("…") and path[1].endswith("name.py")


def test_agy_reports_a_tool_once_while_it_is_active_and_skips_what_it_does_not_know():
    tool = {"step_type": "tool", "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "dir"}}}
    events = events_of("agy", [
        agy_step(step_index=1, state="ACTIVE", **tool),
        agy_step(step_index=1, state="ACTIVE", **tool),  # a second update of the same step
        agy_step(step_index=1, state="DONE", **tool),
        agy_step(step_index=2, state="WAITING_SOMETHING_NEW", **tool),
        agy_step(step_index=3, state="ACTIVE", step_type="a_new_step_type"),
        {"event": "a_new_event"},
        agy_step(step_index=4, state="ACTIVE", **tool),
    ])  # fmt: skip
    assert tools(events) == [("run_command", ""), ("run_command", "")]  # an unmapped tool shows its name and no target


@pytest.mark.parametrize("agent, bad", [
    ("claude", ["not json", "[1]", "", {"type": "assistant", "message": None}, {"type": "assistant", "message": {"content": [7]}}]),
    ("agy", ["{", {"event": "step_update"}, {"event": "step_update", "step_update": "x"}, {"event": "result", "result": None}]),
])  # fmt: skip
def test_a_line_that_cannot_be_read_is_skipped(agent, bad):
    good = used("Glob", pattern="*") if agent == "claude" else agy_step(step_index=9, state="ACTIVE", step_type="tool", tool_name="t")
    assert len(tools(events_of(agent, [*bad, good]))) == 1


def test_tool_results_never_reach_an_event():
    claude = [
        used("Read", file_path="a.py"),
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": SECRET}]}, "tool_use_result": SECRET},
    ]
    info = {"name": "read_file", "parameters": {"Path": "a.py"}, "output": SECRET}
    agy = [agy_step(step_index=1, state=s, step_type="tool", tool_name="read_file", tool_info=info) for s in ("ACTIVE", "DONE")]
    for agent, lines in (("claude", claude), ("agy", agy)):
        events = events_of(agent, lines)
        assert tools(events) == [("Read", "a.py")]
        assert "FAKE-SECRET" not in repr(events)


def test_only_an_unusual_rate_limit_status_is_noted_and_in_full():
    info = {"status": "allowed_warning", "resetsAt": 1800000000, "rateLimitType": "five_hour", "overageStatus": "rejected"}
    allowed = {"type": "rate_limit_event", "rate_limit_info": {**info, "status": "allowed"}}
    assert events_of("claude", [allowed]) == []  # overageStatus "rejected" is normal and is not looked at
    (note,) = events_of("claude", [{"type": "rate_limit_event", "rate_limit_info": info}])
    assert note.kind == "notice" and json.loads(note.text.split(": ", 1)[1]) == info


def test_a_notice_is_one_clean_capped_line_and_not_a_tool_call(tmp_path):
    info = {"status": "rejected", "reason": "\x1b[31m\x07\x9bred\r\nnext" + "x" * 5000}
    seen = events_of("claude", [{"type": "rate_limit_event", "rate_limit_info": info}])
    listener = StreamListener("claude", AgentRequest(prompt="p", cwd=tmp_path, on_event=seen.append))
    listener.notice("cannot write \x1b]0;title\x07\n" + "y" * 5000)
    assert [e.kind for e in seen] == ["notice", "notice"] and tools(seen) == []
    for note in seen:
        assert len(note.text) == NOTICE_CHARS and note.text.endswith("…")
        assert not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in note.text)


def test_nothing_is_parsed_without_a_listener():
    StreamListener("claude", AgentRequest(prompt="p", cwd=CWD)).line(json.dumps(used("Read", file_path="a")))


# ---------- through the real reader, with a Python stand-in for the CLI ----------


def stand_in(monkeypatch, agent, argv):
    """The adapter runs `argv` where it would run the CLI."""
    if agent == "claude":
        spec = claude_code.CommandSpec(argv=argv, env=dict(os.environ), stdin_text="prompt")
        monkeypatch.setattr(ClaudeCodeAdapter, "build_command", lambda self, request: spec)
    else:
        monkeypatch.setattr(AntigravityAdapter, "build_command", lambda self, request: antigravity.CommandSpec(argv=argv))


def emit(monkeypatch, tmp_path, agent, text, rc=0, stderr=""):
    source = tmp_path / "emit.bin"
    source.write_bytes(text.encode())
    code = (f"import sys; sys.stdout.buffer.write(open({str(source)!r}, 'rb').read()); "
            f"sys.stderr.write({stderr!r}); sys.exit({rc})")  # fmt: skip
    stand_in(monkeypatch, agent, [sys.executable, "-c", code])


@pytest.mark.parametrize("name", ["claude_tool", "agy_tool"])
def test_a_call_delivers_events_saves_the_raw_bytes_and_returns_the_result(tmp_path, monkeypatch, name):
    agent = name.split("_")[0]
    emit(monkeypatch, tmp_path, agent, fixture(name))
    seen, raw = [], tmp_path / "run" / f"{agent}.jsonl"
    r = ADAPTERS[agent]().run(AgentRequest(prompt="p", cwd=tmp_path, on_event=seen.append, raw_stream_path=raw))
    assert r.ok and [t for t, _ in tools(seen)] == ["Read"]
    assert raw.read_bytes() == fixture(name).encode()


def test_a_listener_that_raises_does_not_fail_the_call(tmp_path, monkeypatch):
    emit(monkeypatch, tmp_path, "claude", stream(used("Read", file_path="a"), claude_result()))

    def broken(event):
        raise ValueError("a broken view")

    assert ClaudeCodeAdapter().run(AgentRequest(prompt="p", cwd=tmp_path, on_event=broken)).ok


def test_a_raw_file_that_cannot_be_written_is_noted(tmp_path, monkeypatch):
    emit(monkeypatch, tmp_path, "claude", stream(claude_result()))
    seen = []
    r = ClaudeCodeAdapter().run(AgentRequest(prompt="p", cwd=tmp_path, on_event=seen.append, raw_stream_path=tmp_path))
    assert r.ok and [e.text for e in seen if e.kind == "notice"][0].startswith("cannot write ")


@pytest.mark.parametrize("agent", ["claude", "agy"])
def test_a_result_line_over_2_mb_gives_the_whole_result(tmp_path, monkeypatch, agent):
    big = "x\u2028" * 1_100_000
    line = claude_result(result=big) if agent == "claude" else {"event": "result", "result": {"status": "SUCCESS", "response": big}}
    emit(monkeypatch, tmp_path, agent, json.dumps(line, ensure_ascii=False) + "\n")
    r = ADAPTERS[agent]().run(AgentRequest(prompt="p", cwd=tmp_path))
    assert r.ok and len(r.text) >= 2_000_000 and r.text == big.strip()


def test_a_chatty_orphan_still_gives_an_ok_result(tmp_path, monkeypatch, limits):  # noqa: F811
    limits(ORPHAN_QUIET_S=1.0, ORPHAN_LIMIT_S=1.5)
    say = f"print({json.dumps(claude_result())!r}, flush=True)"
    stand_in(monkeypatch, "claude", family(tmp_path, first=say, chatty=True))
    r = ClaudeCodeAdapter().run(AgentRequest(prompt="p", cwd=tmp_path, timeout_s=60))
    assert r.ok and r.text == "done"
    assert_both_dead(tmp_path)


@pytest.mark.parametrize("finished, saved", [(True, True), (True, False), (False, True)])
def test_a_time_limit_says_when_a_complete_result_had_arrived(tmp_path, monkeypatch, finished, saved):
    line = json.dumps(claude_result() if finished else said("still working"))
    stand_in(monkeypatch, "claude", [sys.executable, "-c", f"import time; print({line!r}, flush=True); time.sleep(60)"])
    raw = tmp_path / "planner_stream_1.jsonl" if saved else None
    r = ClaudeCodeAdapter().run(AgentRequest(prompt="p", cwd=tmp_path, timeout_s=4, raw_stream_path=raw))
    assert r.error_kind is ErrorKind.TIMEOUT
    expected = "timed out after 4s"
    if finished:
        expected += "; a complete result had arrived" + (f", raw stream: {raw}" if saved else "")
    assert r.text == expected


def test_a_stream_cut_off_before_its_result_is_bad_json_without_its_content():
    for agent, first in (("claude", said("usage limit reached")), ("agy", {"event": "init"})):
        r = parsed(agent, stream(first))
        assert r.error_kind is ErrorKind.BAD_JSON and "without a result" in r.text and "usage limit" not in r.text


# ---------- where a rate limit may come from ----------


def test_streamed_text_and_tool_output_never_count_and_never_reach_the_error_text():
    body = stream(said("usage limit reached, 429"), {"type": "user", "message": {"content": SECRET}})
    r = parsed("claude", body, rc=1)
    assert r.error_kind is ErrorKind.EXIT_NONZERO and r.text == "exit code 1: no error detail on stderr or in the final event"
    r = parsed("claude", body + stream(claude_result(is_error=True, subtype="error_max_turns", result="quota 429")), rc=1)
    assert r.error_kind is ErrorKind.EXIT_NONZERO and r.text == "exit code 1: is_error=True, subtype=error_max_turns"


NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def routed_call(tmp_path, monkeypatch, result, rc, stderr):
    """One planner call (claude opus first) through the router; returns (routed, how many calls, the cooldowns)."""
    emit(monkeypatch, tmp_path, "claude", stream(result), rc=rc, stderr=stderr)
    calls = []

    class Counting(ClaudeCodeAdapter):
        def run(self, request):
            calls.append(request.model)
            return super().run(request)

    db = tmp_path / "orch.db"
    routed = call_role("planner", lambda e: AgentRequest(prompt="p", cwd=tmp_path), lambda n: Counting(), load_config(),
                       now=NOW, db_path=db)  # fmt: skip
    return routed, calls, budget.active_cooldowns(NOW, db)


@pytest.mark.parametrize("rc, result_kw", [(1, {}), (0, {"is_error": True}), (1, {"is_error": True})])
def test_a_limit_seen_only_on_stderr_takes_nothing_from_the_result_text(tmp_path, monkeypatch, rc, result_kw):
    real, far = NOW + timedelta(hours=3), NOW + timedelta(days=6)
    lure = claude_result(result=f"opus only, resets {far.isoformat()}", **result_kw)  # names the model being called
    _, calls, cooldowns = routed_call(tmp_path, monkeypatch, lure, rc, f"usage limit reached, resets {real.isoformat()}")
    assert calls == ["opus"]  # every claude model is cooling, so there is no hop: the word "opus" was not believed
    assert [(c.model, c.until) for c in cooldowns] == [("*", real)]


@pytest.mark.parametrize("rc", [0, 1])
def test_a_limit_in_the_failed_results_fields_takes_its_reset_time(tmp_path, monkeypatch, rc):
    reset = NOW + timedelta(hours=2)
    result = claude_result(is_error=True, api_error_status=429, result=f"You've hit your limit, resets {reset.isoformat()}")
    routed, _, cooldowns = routed_call(tmp_path, monkeypatch, result, rc, "")
    assert routed.paused and [c.until for c in cooldowns] == [reset]


def test_a_successful_result_starts_no_cooldown_whatever_it_or_the_stream_says(tmp_path, monkeypatch):
    rejected = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1800000000}}
    emit_text = claude_result(result="usage limit reached, 429", api_error_status=429)
    emit(monkeypatch, tmp_path, "claude", stream(rejected, emit_text))
    db = tmp_path / "orch.db"
    routed = call_role("planner", lambda e: AgentRequest(prompt="p", cwd=tmp_path), lambda n: ClaudeCodeAdapter(),
                       load_config(), now=NOW, db_path=db)  # fmt: skip
    assert routed.result.ok and budget.active_cooldowns(NOW, db) == []
