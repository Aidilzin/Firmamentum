"""/run /plan /exec /resume /approve /answer /reject in the shell: each reaches the right service with the session repo, the overrides
and the step; every question defaults to No and then nothing is spent. Fake adapters only (the `no_real_cli` fixture guards it)."""

import json
import time
from types import SimpleNamespace

import pytest
from plan_factory import good_plan, step
from test_executor import PASS_CMD, FakeBuilder, edit, env  # noqa: F401  (a fixture)
from test_services import planner

from orch import sandbox, services
from orch.executor import ExecOutcome
from orch.shell.dispatch import dispatch
from orch.shell.parse import parse_line
from orch.shell.registry import REGISTRY
from shell_golden import check
from shell_helpers import make_run, no_real_cli, rig  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")
CFG_TOP = {"review": "off", "max_repair_rounds": 0}


def mk(tmp_path, **kw):
    """A shell session whose repo is `demo`, the folder the shell is opened in."""
    return rig(tmp_path, {"demo": "proj"}, cwd=tmp_path / "proj", **kw)


def settle(r, timeout=60.0):
    """Pump the controller until its job has ended (the box does this every 100 ms)."""
    c, end = r.shell.controller, time.monotonic() + timeout
    while c.active and time.monotonic() < end:
        c.wait(0.05)
        c.pump()
    assert not c.active, "the job did not finish"


def run_line(r, text, answer=True):
    r.answer = answer
    r.out.clear()
    dispatch(r.shell, parse_line(text, REGISTRY), r.console, lambda q: r.asked.append(q) or r.answer)


def fake_adapter(r, actions):
    fb = FakeBuilder(actions)
    r.shell.get_adapter = lambda name: fb
    return fb


def real_repo_rig(tmp_path, env, **kw):  # noqa: F811
    repo, setup, executor = env
    r = mk(tmp_path, repo_options={"test_command": PASS_CMD}, top=CFG_TOP, **kw)
    return repo, setup, r


# ---- questions and refusals: no process, no git ----


def test_run_asks_after_showing_who_does_what_and_n_spends_nothing(tmp_path):
    r = mk(tmp_path, top=CFG_TOP)
    fb = fake_adapter(r, [])
    run_line(r, "/run fix the bug", answer=False)
    assert r.asked == ["This plans and builds with the models above and uses plan quota."]
    assert "plans" in r.said and "builds" in r.said and "tokens" in r.said and "Nothing was spent" in r.said
    assert fb.requests == [] and not r.shell.controller.active
    check("run_confirm", r.said, tmp_path)


def test_run_with_no_test_command_refuses_before_the_question(tmp_path):
    r = mk(tmp_path, repo_options={"test_command": ""})
    run_line(r, "/run fix the bug")
    assert r.asked == [] and "no test_command" in r.said and not r.shell.controller.active


def test_run_without_docker_refuses_before_the_question(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "docker_probe", lambda image: sandbox.ProbeResult(False, detail="the Docker engine is not running"))
    sandbox.clear_cache()
    r = mk(tmp_path)
    run_line(r, "/run fix the bug")
    assert r.asked == [] and "Docker" in r.said and not r.shell.controller.active
    check("run_refused_no_docker", r.said, tmp_path)


def test_plan_asks_and_n_spends_nothing(tmp_path):
    r = mk(tmp_path)
    fb = fake_adapter(r, [])
    run_line(r, "/plan make a plan", answer=False)
    assert r.asked == ["This makes one planner call and uses plan quota."] and fb.requests == []


def test_resume_before_resume_after_says_when_and_asks_nothing(tmp_path):
    r = mk(tmp_path)
    make_run(tmp_path, status="paused", resume_after="2999-01-01T10:00:00+00:00")
    r.shell.run_id = r.shell.newest_run()
    run_line(r, "/resume")
    assert r.asked == [] and "paused until" in r.said and "/resume --force" in r.said and not r.shell.controller.active
    check("resume_blocked", r.said, tmp_path)


def test_a_second_run_command_while_a_job_works_is_refused(tmp_path):
    r = mk(tmp_path)
    import threading

    gate = threading.Event()
    from orch.shell.controller import Job

    r.shell.controller.start(Job("run", lambda ctx: gate.wait(5)))
    run_line(r, "/run another thing")
    assert r.asked == [] and "a run is active" in r.said
    gate.set()
    settle(r)


# ---- each command reaches the right service (the executor is replaced by a recorder) ----


@pytest.fixture
def recorder(monkeypatch):
    calls = []
    monkeypatch.setattr(services, "build_executor", lambda target, run_dir, cfg, get_adapter, **kw: SimpleNamespace(
        cancel=lambda: None, stop_now=lambda: None, target=target, cfg=cfg, kw=kw))  # fmt: skip
    monkeypatch.setattr(services, "drive", lambda ex, action="start", **kw: calls.append((action, kw, ex.target.name, ex.cfg)) or ExecOutcome("done"))
    return calls


def stored(tmp_path, **meta):
    d = make_run(tmp_path, **meta)
    return d


def test_exec_resume_approve_answer_reject_reach_the_executor_with_their_arguments(tmp_path, recorder):
    r = mk(tmp_path, top=CFG_TOP)
    stored(tmp_path, status="awaiting_approval", steps={"s1": {"status": "done"}, "s2": {"status": "awaiting_approval"}})
    r.shell.run_id = r.shell.newest_run()
    for line, expect in [
        ("/exec", ("start", {})),
        ("/resume", ("resume", {})),
        ("/approve", ("approve", {"step_id": "s2", "retry": False})),
        ("/approve s2 --retry", ("approve", {"step_id": "s2", "retry": True})),
        ("/reject", ("reject", {"step_id": "s2"})),
    ]:
        run_line(r, line)
        settle(r)
        assert recorder[-1][0] == expect[0] and recorder[-1][1] == expect[1] and recorder[-1][2] == "demo", line
    assert len(r.asked) == 5 and not r.shell.controller.active


def test_answer_a_step_that_asks_and_the_model_override_is_for_that_command_only(tmp_path, recorder):
    r = mk(tmp_path, top=CFG_TOP)
    stored(tmp_path, status="needs_input", steps={"s1": {"status": "needs_input", "question": "which?"}})
    r.shell.run_id = r.shell.newest_run()
    run_line(r, "/answer use sqlite --model builder=haiku")
    settle(r)
    action, kw, name, cfg = recorder[-1]
    assert action == "answer" and kw == {"step_id": "s1", "text": "use sqlite"} and cfg.roles["builder"][0].label == "claude:haiku"
    assert r.shell.session.overrides == ()  # the next command is back to the configured models


def test_n_at_every_question_makes_zero_calls(tmp_path, recorder):
    r = mk(tmp_path, top=CFG_TOP)
    stored(tmp_path, status="awaiting_approval", steps={"s1": {"status": "awaiting_approval"}})
    r.shell.run_id = r.shell.newest_run()
    for line in ("/exec", "/resume", "/approve", "/reject", "/answer something"):
        run_line(r, line, answer=False)
    assert recorder == [] and not r.shell.controller.active


def test_approve_with_nothing_waiting_says_so_and_asks_nothing(tmp_path, recorder):
    r = mk(tmp_path, top=CFG_TOP)
    stored(tmp_path, status="done", steps={"s1": {"status": "done"}})
    r.shell.run_id = r.shell.newest_run()
    run_line(r, "/approve")
    assert r.asked == [] and "no step is waiting" in r.said


# ---- a whole /run with fake adapters (a temporary git repo) ----


def test_run_plans_then_builds_and_shows_the_result(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fb = fake_adapter(r, [planner(good_plan(steps=[step("s1")])), edit({"src/s1.py": "a = 1\n"})])
    run_line(r, "/run add storage")
    assert r.shell.controller.active
    settle(r)
    text = r.said
    assert "Result: done" in text and "s1: done, committed" in text and "Run: " in text
    assert len(fb.requests) == 2  # one planner call, one builder call
    meta = json.loads((next((repo / ".orch" / "runs").iterdir()) / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "done" and r.shell.run_id == next((repo / ".orch" / "runs").iterdir()).name


def test_plan_makes_one_call_and_stops_at_the_plan(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fb = fake_adapter(r, [planner(good_plan(steps=[step("s1")]))])
    run_line(r, "/plan add storage")
    settle(r)
    assert len(fb.requests) == 1 and "planned" in r.said and "/exec" in r.said and "Result:" not in r.said


def test_plan_that_asks_a_question_is_answered_with_answer(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    ask = good_plan(needs_input=True, question="Which database?", steps=[])
    fb = fake_adapter(r, [planner(ask), planner(good_plan(steps=[step("s1")]))])
    run_line(r, "/plan add storage")
    settle(r)
    assert "Which database?" in r.said and "/answer" in r.said
    run_line(r, "/answer sqlite")
    settle(r)
    assert len(fb.requests) == 2 and "planned" in r.said.lower()
    assert "Answer: sqlite" in (next((repo / ".orch" / "runs").iterdir()) / "request.md").read_text(encoding="utf-8")


def test_a_run_that_waits_for_you_ends_with_the_stop_panel_and_the_next_command(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    risky = good_plan(steps=[step("s1", flags=["new_dependency"])])
    fake_adapter(r, [planner(risky), edit({"requirements.txt": "left-pad\n"})])
    run_line(r, "/run add a dependency")
    settle(r)
    assert "awaiting_approval" in r.said and "/approve" in r.said


# ---- /merge, /ask, /sandbox test ----


def merge_result(outcome, **kw):
    base = dict(outcome=outcome, branch="orch/r1", target="main", sha="abcdef123456", target_sha="0123456789ab", tests_detail="3 passed", tests_file=None)
    return SimpleNamespace(**{**base, **kw})


def merge_rig(tmp_path, monkeypatch, result):
    r = mk(tmp_path, top=CFG_TOP)
    make_run(tmp_path, status="done", steps={"s1": {"status": "done"}})
    r.shell.run_id = r.shell.newest_run()
    calls = []
    monkeypatch.setattr(services, "merge", lambda target, run_dir, **kw: calls.append((run_dir.name, kw)) or result)
    return r, calls


def test_merge_asks_with_default_no_and_n_merges_nothing(tmp_path, monkeypatch):
    r, calls = merge_rig(tmp_path, monkeypatch, merge_result("merged"))
    run_line(r, "/merge", answer=False)
    assert r.asked == ["Merge into the current branch if the tests pass? Never pushes."] and calls == [] and not r.shell.controller.active


def test_merge_pass_and_fail_lines_are_the_ones_the_one_shot_command_prints(tmp_path, monkeypatch):
    from orch import report

    for outcome, extra in [("merged", {}), ("tests_failed", {"tests_detail": "1 failed", "tests_file": "C:/out.txt"}), ("cancelled", {}), ("cannot_run", {"tests_detail": "no docker"})]:
        res = merge_result(outcome, **extra)
        r, calls = merge_rig(tmp_path / outcome, monkeypatch, res) if (tmp_path / outcome).mkdir() is None else None
        run_line(r, "/merge --allow-main")
        settle(r)
        expected = [text for text, _ in report.merge_lines(res, calls[0][0], True)]
        assert all(text in r.said for text in expected), outcome
        assert calls[0][1]["allow_main"] is True
        if outcome in ("merged", "tests_failed"):
            check(f"merge_{'pass' if outcome == 'merged' else 'failed'}_shell", r.said, tmp_path)


def test_merge_refused_by_the_service_is_one_error_line(tmp_path, monkeypatch):
    r, _ = merge_rig(tmp_path, monkeypatch, None)
    monkeypatch.setattr(services, "merge", lambda *a, **kw: (_ for _ in ()).throw(services.ServiceError("the run has no branch yet")))
    run_line(r, "/merge")
    settle(r)
    assert "Error: the run has no branch yet" in r.said


def test_ask_sends_the_prompt_to_the_named_agent_after_a_question(tmp_path):
    from orch.adapters.fake import FakeAdapter

    r = mk(tmp_path)
    fake = FakeAdapter(text="PONG")
    r.shell.get_adapter = lambda name: fake
    run_line(r, "/ask --agent claude --model sonnet Reply PONG", answer=False)
    assert fake.requests == [] and r.asked == ["This makes one call and uses plan quota."]
    run_line(r, "/ask --agent claude --model sonnet Reply PONG")
    settle(r)
    assert [(q.prompt, q.model) for q in fake.requests] == [("Reply PONG", "sonnet")]
    assert "PONG" in r.said and "[claude | sonnet" in r.said
    check("ask_shell", r.said, tmp_path)


def test_ask_needs_an_agent(tmp_path):
    r = mk(tmp_path)
    run_line(r, "/ask Reply PONG")
    assert r.asked == [] and "Usage: /ask --agent" in r.said


def test_sandbox_test_runs_as_a_job_and_prints_the_output_and_the_verdict(tmp_path, monkeypatch):
    r = mk(tmp_path, top=CFG_TOP)
    res = SimpleNamespace(run=SimpleNamespace(stdout="3 passed in 0.1s\n", stderr=""), blocked=[], message="Sandbox tests PASS (exit 0)", verdict="pass", exit_code=0)
    calls = []
    monkeypatch.setattr(services, "sandbox_test", lambda target, cfg, **kw: calls.append(kw) or res)
    run_line(r, "/sandbox test --timeout 30 --retest")
    settle(r)
    assert r.asked == [] and calls[0]["timeout_s"] == 30 and calls[0]["retest"] is True and calls[0]["probe"] is False
    assert "3 passed" in r.said and "Sandbox tests PASS" in r.said
    check("sandbox_test_shell", r.said, tmp_path)


def test_sandbox_test_refusal_is_an_error_line(tmp_path):
    r = mk(tmp_path, repo_options={"sandbox": "off"})
    run_line(r, "/sandbox test")
    settle(r)
    assert "sandbox: off" in r.said


# ---- free text ----


def say(r, text, choice=""):
    r.choice = choice
    r.asked.clear()
    r.out.clear()
    dispatch(r.shell, parse_line(text, REGISTRY), r.console, lambda q: r.asked.append(q) or False)


@pytest.mark.parametrize("choice", ["", "n", "no", "x", "rp", "yes"])
def test_free_text_that_is_not_run_or_plan_is_no_and_spends_nothing(tmp_path, choice):
    r = mk(tmp_path, top=CFG_TOP)
    fb = fake_adapter(r, [])
    say(r, "please fix the bug", choice)
    assert r.asked == ["Run this task? [r]un  [p]lan  [N]o"] and fb.requests == [] and "Nothing was spent" in r.said
    assert not r.shell.controller.active


def test_free_text_question_golden(tmp_path):
    r = mk(tmp_path, top=CFG_TOP)
    fake_adapter(r, [])
    say(r, "please fix the bug", "")
    check("free_text_question", "\n".join([r.said.rstrip(), *r.asked]) + "\n", tmp_path)


def test_a_cancelled_question_is_no(tmp_path):
    r = mk(tmp_path, top=CFG_TOP)
    fb = fake_adapter(r, [])
    r.shell.choose = lambda q: ""  # what the loop returns for Ctrl-C and Ctrl-D
    dispatch(r.shell, parse_line("fix it", REGISTRY), r.console, lambda q: False)
    assert fb.requests == []


def test_free_text_p_makes_one_planner_call_and_no_more(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fb = fake_adapter(r, [planner(good_plan(steps=[step("s1")]))])
    say(r, "add storage", "p")
    settle(r)
    assert len(fb.requests) == 1 and "planned" in r.said and "Result:" not in r.said


def test_free_text_r_plans_then_builds(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fb = fake_adapter(r, [planner(good_plan(steps=[step("s1")])), edit({"src/s1.py": "a = 1\n"})])
    say(r, "add storage", "r")
    settle(r)
    assert len(fb.requests) == 2 and "Result: done" in r.said


def test_the_same_free_text_typed_again_asks_again(tmp_path):
    r = mk(tmp_path, top=CFG_TOP)
    fake_adapter(r, [])
    for _ in range(2):
        say(r, "fix it", "n")
        assert len(r.asked) == 1


def test_free_text_with_no_test_command_refuses_with_the_plan_hint(tmp_path):
    r = mk(tmp_path, repo_options={"test_command": ""})
    say(r, "fix it", "r")
    assert r.asked == [] and "no test_command" in r.said and "/plan <task> still works" in r.said
