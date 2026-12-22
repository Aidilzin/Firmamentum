"""What the executor, the planner, /ask and `orch clean` do with a call's stream: activity, raw files, notices."""

import time

from plan_factory import good_plan, step
from shell_helpers import no_real_cli, rig  # noqa: F401
from test_executor import edit, env  # noqa: F401  (env is a fixture)
from test_phase4 import ON, issue, review, write_cfg
from typer.testing import CliRunner

from orch import cli, runlock, services
from orch.adapters import FakeAdapter
from orch.adapters.base import AgentResult, AgentStreamEvent, ErrorKind
from orch.config import load_config
from orch.events import AgentActivity, AgentFinished, BURST_LINES
from orch.runs import load_meta
from orch.shell.console import ShellConsole
from orch.shell.controller import Job, RunController


def tool(name, target):
    return AgentStreamEvent("tool_use", tool=name, target=target)


def streaming(then, events=()):
    """A call that writes its raw stream (as the process runner would), reports `events`, then does `then`."""

    def action(req):
        req.raw_stream_path.write_bytes(b"{}\n")
        for e in events:
            req.on_event(e)
        return then(req)

    return action


def rate_limited(req):
    return AgentResult(agent="claude", ok=False, error_kind=ErrorKind.RATE_LIMITED, text="usage limit reached for opus")


def one_step():
    return good_plan(steps=[step("s1")])


def relative(run_dir, requests):
    return [r.raw_stream_path.relative_to(run_dir).as_posix() for r in requests]


# ---- the executor ----


def test_tool_calls_become_activity_and_the_agents_words_do_not(env):
    _, setup, executor = env
    run_dir, rr = setup()
    events = [
        tool("Read", "a.py"),
        AgentStreamEvent("assistant_text", text="SECRET WORDS"),
        AgentStreamEvent("result", text="SECRET RESULT", tokens=5),
    ]
    ex, _ = executor(run_dir, rr, [streaming(edit({"src/s1.py": "a = 1\n"}), events),
                                   streaming(edit({"src/s2.py": "b = 2\n"}), [tool("Edit", "src/s2.py")])])  # fmt: skip
    seen = []
    ex.on_event = seen.append
    assert ex.start().status == "done"
    acts = [e for e in seen if isinstance(e, AgentActivity)]
    assert [(a.step_id, a.role, a.tool, a.target, a.quiet, a.more) for a in acts] == [
        ("s1", "builder", "Read", "a.py", False, 0),
        ("s2", "builder", "Edit", "src/s2.py", False, 0),
    ]
    assert acts[0].call_id != acts[1].call_id
    assert acts[0].meta["steps"]["s1"]["status"] == "running"  # the saved snapshot of that moment
    assert seen.index(acts[0]) < next(i for i, e in enumerate(seen) if isinstance(e, AgentFinished))
    assert "SECRET" not in repr([(type(e).__name__, getattr(e, "text", ""), getattr(e, "target", "")) for e in seen])


def test_every_call_saves_its_raw_stream_under_its_step(env):
    _, setup, executor = env
    run_dir, rr = setup(one_step())
    ex, fb = executor(run_dir, rr, [streaming(edit({"src/s1.py": "a = 1\n"})), streaming(review("reject", [issue()])),
                                    streaming(edit({"src/s1.py": "a = 2\n"})), streaming(review("approve"))], **ON)  # fmt: skip
    assert ex.start().status == "done"
    assert relative(run_dir, fb.requests) == [
        "steps/s1/builder_stream_1.jsonl",
        "steps/s1/reviewer_stream_1.jsonl",
        "steps/s1/repair_stream_1.jsonl",
        "steps/s1/reviewer_stream_2.jsonl",
    ]


def test_a_fallback_hop_in_a_run_keeps_both_raw_streams(env):
    _, setup, executor = env
    run_dir, rr = setup(one_step())
    ex, fb = executor(run_dir, rr, [streaming(edit({"src/s1.py": "a = 1\n"})), streaming(rate_limited),
                                    streaming(review("approve"))], **ON)  # fmt: skip
    assert ex.start().status == "done"
    assert relative(run_dir, fb.requests)[1:] == ["steps/s1/reviewer_stream_1.jsonl", "steps/s1/reviewer_stream_1_hop1.jsonl"]
    assert all(r.raw_stream_path.is_file() for r in fb.requests)


def test_a_notice_goes_to_the_notice_sink_and_is_never_activity(env):
    _, setup, executor = env
    run_dir, rr = setup(one_step())
    logs, notices, seen = [], [], []
    ex, _ = executor(run_dir, rr, [streaming(edit({"src/s1.py": "a = 1\n"}), [AgentStreamEvent("notice", text="odd status")])],
                     logs=logs)  # fmt: skip
    ex.on_event, ex.notice = seen.append, notices.append
    assert ex.start().status == "done"
    assert notices == ["[s1] odd status"]
    assert not any("odd status" in line for line in logs)
    assert not any(isinstance(e, AgentActivity) for e in seen)


def test_without_a_consumer_the_stream_is_still_saved_and_notices_are_logged(env):
    _, setup, executor = env
    run_dir, rr = setup(one_step())
    logs = []
    events = [tool("Read", "a.py"), AgentStreamEvent("notice", text="odd status")]
    ex, fb = executor(run_dir, rr, [streaming(edit({"src/s1.py": "a = 1\n"}), events)], logs=logs)
    assert ex.start().status == "done"
    assert relative(run_dir, fb.requests) == ["steps/s1/builder_stream_1.jsonl"]
    assert "[s1] odd status" in logs


def test_every_tool_call_keeps_its_line_at_normal_rates_and_a_burst_is_summed_up(env):
    _, setup, executor = env
    run_dir, rr = setup()
    quiet_calls = 5
    ex, _ = executor(run_dir, rr, [
        streaming(edit({"src/s1.py": "a = 1\n"}), [tool("Read", f"{i}.py") for i in range(BURST_LINES)]),
        streaming(edit({"src/s2.py": "b = 2\n"}), [tool("Read", f"{i}.py") for i in range(BURST_LINES + quiet_calls)]),
    ])  # fmt: skip
    seen = []
    ex.on_event = seen.append
    assert ex.start().status == "done"
    acts = [e for e in seen if isinstance(e, AgentActivity)]
    first = [a for a in acts if a.step_id == "s1"]
    assert [a.target for a in first] == [f"{i}.py" for i in range(BURST_LINES)] and not any(a.quiet or a.more for a in first)
    second = [a for a in acts if a.step_id == "s2"]
    assert sum(a.quiet for a in second) == quiet_calls
    assert [a.more for a in second if a.more] == [quiet_calls]
    finished = [i for i, e in enumerate(seen) if isinstance(e, AgentFinished)]
    assert seen.index(next(a for a in second if a.more)) < finished[1]


# ---- planning and /ask ----


def planned(agent="claude"):
    return AgentResult(agent=agent, ok=True, error_kind=ErrorKind.OK, structured=good_plan(), total_tokens=1)


def test_scout_and_planner_report_activity_and_save_their_streams_in_the_run_folder(env):
    _, setup, _ = env
    _, rr = setup()
    fakes = {
        "claude": FakeAdapter([planned()], events=[tool("Glob", "**/*.py")]),
        "agy": FakeAdapter(text="summary", agent_name="agy", events=[tool("Read", "a.py")]),
    }
    seen = []

    def activity(role, run_id):
        def listener(event):
            seen.append((role, run_id, event.tool, event.target))

        listener.flush = lambda: None
        return listener

    out = services.plan_run("add a thing", rr, load_config(), lambda name: fakes[str(getattr(name, "value", name))],
                            scout=True, activity=activity)  # fmt: skip
    run = out.run_dir.name
    assert seen == [("scout", run, "Read", "a.py"), ("planner", run, "Glob", "**/*.py")]
    assert relative(out.run_dir, fakes["agy"].requests) == ["scout_stream_1.jsonl"]
    assert relative(out.run_dir, fakes["claude"].requests) == ["planner_stream_1.jsonl"]


def test_ask_passes_the_listener_on_and_saves_no_raw_stream(tmp_path):
    fake, seen = FakeAdapter(events=[tool("Read", "a.py")]), []
    services.ask("claude", "hi", model=None, cwd=tmp_path, db_path=tmp_path / "u.db", get_adapter=lambda name: fake,
                 on_event=seen.append)  # fmt: skip
    assert [e.target for e in seen] == ["a.py"]
    assert fake.requests[0].raw_stream_path is None


# ---- the shell ----


def test_the_shell_shows_a_notice_and_keeps_it_and_activity_out_of_the_transcript(tmp_path):
    recorded, shown = [], []

    class Seen:
        def add(self, kind, text):
            recorded.append(text)

    r = rig(tmp_path)
    console = ShellConsole(lambda: r.shell.session.theme, write=shown.append, width=200, transcript=Seen)
    controller = RunController(console, r.shell)

    def work(ctx):
        ctx.log("an ordinary line")
        ctx.notice("NOTICE-TEXT from the stream")
        listener = ctx.activity("planner", "run-1")
        listener(tool("Read", "TARGET-TEXT.py"))
        listener(AgentStreamEvent("assistant_text", text="WORDS-TEXT"))
        listener.flush()

    controller.start(Job("ask", work))
    deadline = time.monotonic() + 5
    while controller.job is not None and time.monotonic() < deadline:
        controller.wait(0.05)
        controller.pump()
    said, kept = "".join(shown), "".join(recorded)
    assert "an ordinary line" in said and "NOTICE-TEXT" in said and "WORDS-TEXT" not in said
    assert "an ordinary line" in kept
    assert "NOTICE-TEXT" not in kept and "TARGET-TEXT" not in kept and "WORDS-TEXT" not in kept


def test_slash_ask_gives_the_call_a_listener(tmp_path):
    r = rig(tmp_path)
    r.shell.session.set_repo("demo")
    fake = FakeAdapter(events=[tool("Read", "a.py")])
    r.shell.get_adapter = lambda name: fake
    r.answer = True
    r.run("/ask --agent claude hi")
    deadline = time.monotonic() + 5
    while r.shell.controller.job is not None and time.monotonic() < deadline:
        r.shell.controller.wait(0.05)
        r.shell.controller.pump()
    assert fake.requests[0].on_event is not None and fake.requests[0].raw_stream_path is None


# ---- orch clean ----


def stream_files(run_dir):
    return sorted(p.relative_to(run_dir).as_posix() for p in run_dir.rglob("*_stream_*.jsonl"))


def leave_streams(run_dir):
    (run_dir / "steps" / "s1").mkdir(parents=True, exist_ok=True)
    for name in ("planner_stream_1.jsonl", "scout_stream_1.jsonl", "steps/s1/reviewer_stream_1_hop1.jsonl"):
        (run_dir / name).write_bytes(b"{}\n")


def test_clean_removes_the_streams_of_an_executed_run_and_keeps_the_rest(env):
    _, setup, executor = env
    run_dir, rr = setup(one_step())
    ex, _ = executor(run_dir, rr, [streaming(edit({"src/s1.py": "a = 1\n"}))])
    assert ex.start().status == "done"
    leave_streams(run_dir)
    kept = sorted(p.name for p in run_dir.rglob("*") if p.is_file() and "_stream_" not in p.name)
    r = services.clean_run(rr, run_dir)
    assert r.executed and r.removed and r.streams == 4
    assert stream_files(run_dir) == []
    assert sorted(p.name for p in run_dir.rglob("*") if p.is_file()) == kept
    assert {"meta.json", "plan.json", "builder_raw.json"} <= set(kept)


def test_clean_removes_the_streams_of_a_plan_only_run(env):
    _, setup, _ = env
    run_dir, rr = setup()
    leave_streams(run_dir)
    r = services.clean_run(rr, run_dir)
    assert not r.executed and r.streams == 3
    assert stream_files(run_dir) == [] and (run_dir / "plan.json").is_file() and load_meta(run_dir)["status"] == "planned"


def test_clean_leaves_the_streams_of_a_run_that_is_held(env):
    _, setup, _ = env
    run_dir, rr = setup()
    leave_streams(run_dir)
    lock = runlock.acquire(run_dir)
    try:
        assert services.clean_run(rr, run_dir).streams == 0
    finally:
        lock.release()
    assert len(stream_files(run_dir)) == 3


def test_the_clean_command_says_how_many_streams_it_removed(env, tmp_path, monkeypatch):
    repo, setup, _ = env
    run_dir, _ = setup()
    write_cfg(tmp_path, monkeypatch, repo)
    leave_streams(run_dir)
    r = CliRunner().invoke(cli.app, ["clean", run_dir.name, "--repo", "demo"])
    assert r.exit_code == 0, r.output
    assert r.output.splitlines()[-2:] == ["The run was never executed.", "Removed 3 saved agent stream files."]
    r = CliRunner().invoke(cli.app, ["clean", run_dir.name, "--repo", "demo"])
    assert r.output.splitlines()[-1] == "Nothing to clean: the run was never executed."
