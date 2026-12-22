"""Stream events on the adapter interface: the request fields, the fake's replay and the router's fallback hop."""

from orch.adapters.base import AgentRequest, AgentStreamEvent, ErrorKind, failure
from orch.adapters.fake import FakeAdapter
from orch.config import load_config
from orch.router import call_role

EVENTS = [AgentStreamEvent("tool_use", tool="Read", target="a.py"), AgentStreamEvent("result", tokens=15)]


def request(tmp_path, **kw):
    return AgentRequest(prompt="p", cwd=tmp_path, **kw)


def test_the_stream_fields_are_copied_but_never_serialised(tmp_path):
    req = request(tmp_path, on_event=print, raw_stream_path=tmp_path / "s.jsonl")
    assert {"on_event", "raw_stream_path"} & set(req.model_dump()) == set()
    assert "on_event" not in req.model_dump_json()
    copy = req.model_copy(update={"model": "sonnet"})
    assert copy.on_event is print and copy.raw_stream_path == tmp_path / "s.jsonl"


def test_the_fake_replays_its_events_on_every_call(tmp_path):
    fake, seen = FakeAdapter(events=EVENTS), []
    for _ in range(2):
        assert fake.run(request(tmp_path, on_event=seen.append)).text == "PONG"
    assert seen == EVENTS + EVENTS
    assert fake.run(request(tmp_path)).ok  # nobody listening


def hopping_call(tmp_path, raw_stream_path):
    """A planner call whose first try is rate limited, so it hops once. Returns the raw paths both tries were given."""
    fake = FakeAdapter([failure("claude", ErrorKind.RATE_LIMITED, "usage limit reached for opus"), FakeAdapter().run(request(tmp_path))])
    routed = call_role("planner", lambda entry: request(tmp_path, raw_stream_path=raw_stream_path), lambda name: fake,
                       load_config(), db_path=tmp_path / "orch.db")  # fmt: skip
    assert routed.result.ok and routed.fallback
    return [r.raw_stream_path for r in fake.requests]


def test_a_fallback_hop_saves_its_raw_stream_beside_the_first(tmp_path):
    first = tmp_path / "planner_stream_1.jsonl"
    assert hopping_call(tmp_path, first) == [first, tmp_path / "planner_stream_1_hop1.jsonl"]


def test_a_fallback_hop_without_a_raw_path_stays_without_one(tmp_path):
    assert hopping_call(tmp_path, None) == [None, None]
