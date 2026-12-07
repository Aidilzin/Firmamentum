"""The quick commands: stored data in, text out. No git, no terminal, no real CLI, no model call."""

import json

import pytest

from orch import budget, doctor, services
from orch.shell.quick import slash_line
from orch.services import NextAction
from shell_helpers import RUN_ID, make_run, no_real_cli, rig  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

WAITING = {
    "status": "awaiting_approval",
    "steps": {"s1": {"status": "awaiting_approval", "stage": "approval", "rule": "protected", "title": "Touch the config", "tokens": 12}},
}
OTHER_RUN = "20261122T000000Z-second"


def started(tmp_path, **meta):
    """A rig on repo demo with one run that waits for approval."""
    make_run(tmp_path, **{**WAITING, **meta})
    r = rig(tmp_path)
    r.run("/repo demo")
    return r


# ---- /status and the slash form of "what next" ----


def test_status_prints_the_table_and_the_next_steps_as_slash_commands(tmp_path):
    r = started(tmp_path)
    r.run("/status")
    assert f"Run: {RUN_ID}  status: awaiting_approval" in r.said
    assert "Needs from you:" in r.said
    assert "  /approve s1   # protected  (or: /reject s1)" in r.said
    assert "orch approve" not in r.said and "--repo" not in r.said


def test_status_of_another_run_tells_you_to_use_it_first(tmp_path):
    started(tmp_path)  # makes the first run
    make_run(tmp_path, run_id=OTHER_RUN, **WAITING)
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/use 20261121")
    r.run(f"/status {OTHER_RUN}")
    assert f"/use {OTHER_RUN}, then /approve s1   # protected  (or: /reject s1)" in r.said
    r.run("/status @last")  # the newest is the other one
    assert f"Run: {OTHER_RUN}" in r.said


def test_status_with_no_run_says_what_to_do(tmp_path):
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/status")
    assert r.said.startswith("Error: no current run; /runs lists them")
    r.run("/status --repo other")
    assert "give a run id or @last" in r.said


def test_status_draws_the_header_for_a_run_that_started(tmp_path):
    r = started(tmp_path)
    r.run("/status")
    assert r.said.index("Touch the config") < r.said.index("Run: ")  # the constellation, then the table


def test_status_text_from_an_agent_cannot_move_the_cursor(tmp_path):
    started(tmp_path, steps={"s1": {"status": "failed", "title": "bad \x1b[2J title", "error": "x\x07y", "tokens": 0}})
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/status")
    assert "\x1b" not in r.said and "\x07" not in r.said and "bad ^[[2J title" in r.said


@pytest.mark.parametrize("kind,here,expected", [
    ("resume", True, "/resume"),
    ("resume", False, "/resume r2"),
    ("exec", False, "/exec r2"),
    ("merge", True, "/merge"),
    ("diff_step", True, "/diff --step s1"),
    ("diff_step", False, "/diff r2 --step s1"),
    ("answer_plan", True, '/answer "<your answer>"'),
    ("answer_step", False, '/use r2, then /answer s1 "<your answer>"'),
    ("reject", True, "/reject s1"),
])  # fmt: skip
def test_slash_command_forms(kind, here, expected):
    a = NextAction(kind, "r2", step="s1")
    assert slash_line(a, "r2" if here else "r1", None).split("   #")[0] == expected


def test_slash_line_keeps_the_comments_and_the_alternatives():
    a = NextAction("diff_run", "r1", reason="review", alt=NextAction("merge", "r1"))
    assert slash_line(a, "r1", None) == "/diff   # review, then: /merge"
    f = NextAction("step_failed", "r1", "s1", "boom", path=None)
    assert slash_line(f, "r1", None) == str(f)
    p = NextAction("plan_again", "r1", reason="planning was cancelled", text='fix "it"')
    assert slash_line(p, "r1", None) == '/plan "fix \\"it\\""   # planning was cancelled'


def test_slash_command_adds_repo_only_when_it_is_not_the_session_repo():
    a = NextAction("resume", "r1", repo="other")
    assert slash_line(a, "r1", "other") == "/resume"
    assert slash_line(a, "r1", "demo") == "/resume --repo other"


# ---- /runs /show /diff /clean ----


def test_runs_lists_the_session_repo_or_the_one_asked_for(tmp_path):
    make_run(tmp_path, "proj", run_id="20261121T000000Z-a")
    make_run(tmp_path, "proj2", run_id="20261122T000000Z-b")
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/runs")
    assert "20261121T000000Z-a" in r.said and "-b" not in r.said
    r.run("/runs --repo other")
    assert "20261122T000000Z-b" in r.said
    r.run("/repo other")
    r.shell.run_id = None
    (tmp_path / "proj2" / ".orch" / "runs" / "20261122T000000Z-b" / "meta.json").unlink()
    r.run("/runs")
    assert "incomplete" in r.said


def test_runs_with_none(tmp_path):
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/runs")
    assert r.said == "(no runs)\n"


def test_show_prints_the_stored_plan_or_says_there_is_none(tmp_path):
    d = make_run(tmp_path)
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/show")
    assert f"Run: {RUN_ID}" in r.said and "(no plan stored" in r.said
    from plan_factory import good_plan

    (d / "plan.json").write_text(json.dumps(good_plan()), encoding="utf-8")
    r.run("/show")
    assert "Goal: Add a version command" in r.said and "[s2] Do s2" in r.said


def test_diff_prints_the_parts_and_a_run_that_never_ran_is_an_error(tmp_path, monkeypatch):
    make_run(tmp_path)
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/diff")
    assert r.said == "Error: this run was never executed.\n"
    seen = {}

    def fake(target, run_dir, step=None):
        seen["step"] = step
        return [services.DiffPart("diff --git a b\n+x \x1b]0;pwn\x07\n"), services.DiffPart("+y\n", "# step s1: UNCOMMITTED\n")]

    monkeypatch.setattr(services, "diff_run", fake)
    r.run("/diff --step s1")
    assert seen["step"] == "s1" and "# step s1: UNCOMMITTED\n+y" in r.said
    assert "\x1b" not in r.said and "^[]0;pwn^G" in r.said


def test_clean_reports_what_happened(tmp_path, monkeypatch):
    make_run(tmp_path)
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/clean")
    assert r.said == "Nothing to clean: the run was never executed.\n"
    monkeypatch.setattr(services, "clean_run", lambda target, run_dir: services.CleanResult(True, True, "C:/wt", "orch/x"))
    r.run("/clean")
    assert r.said == "Removed worktree C:/wt; branch orch/x kept.\n"
    monkeypatch.setattr(services, "clean_run", lambda target, run_dir: services.CleanResult(True, False))
    r.run("/clean")
    assert r.said == "No worktree to remove.\n"


# ---- /usage /cooldowns ----


def test_usage_windows_and_errors(tmp_path):
    r = rig(tmp_path)
    r.run("/usage")
    assert r.said.startswith("Usage, last 7 day(s)") and "(no calls logged)" in r.said
    r.run("/usage --window 5h")
    assert r.said.startswith("Usage, last 5h")
    r.run("/usage --days 2")
    assert r.said.startswith("Usage, last 2 day(s)")
    for bad, msg in (("--window 5x", "bad --window"), ("--days zero", "bad --days"), ("--days 0", "bad --days"), ("--window 1h --days 2", "not both")):
        r.run(f"/usage {bad}")
        assert r.said.startswith("Error:") and msg in r.said


def test_cooldowns_list_clear_and_validate(tmp_path):
    from datetime import datetime, timedelta, timezone

    r = rig(tmp_path)
    r.run("/cooldowns")
    assert r.said == "(no active cooldowns)\n"
    until = datetime.now(timezone.utc) + timedelta(hours=1)
    budget.record_cooldown("claude", "sonnet", until, "limit", db_path=r.shell.session.db_path)
    budget.record_cooldown("agy", "*", until, "limit", db_path=r.shell.session.db_path)
    r.run("/cooldowns")
    assert r.said.count("until") == 2
    r.run("/cooldowns --clear claude")
    assert r.said == "Cleared 1 cooldown(s) for claude.\n"
    r.run("/cooldowns --clear")
    assert r.said == "Cleared 1 cooldown(s).\n"
    r.run("/cooldowns gemini --clear")
    assert "unknown agent 'gemini'" in r.said
    r.run("/cooldowns claude")
    assert "only goes with --clear" in r.said


# ---- /doctor /version /sandbox ----


@pytest.fixture
def canned_doctor(monkeypatch):
    calls = {"run": 0, "live": 0}

    def run_checks(ctx=None):
        calls["run"] += 1
        return [doctor.Check("tools", doctor.OK, "claude found"), doctor.Check("docker", doctor.WARN, "engine off", "start Docker Desktop")]

    def live_checks(get_adapter, run=None, only=("claude", "agy")):
        calls["live"] += 1
        return [doctor.Check("live claude", doctor.OK, "PONG")]

    monkeypatch.setattr(doctor, "run_checks", run_checks)
    monkeypatch.setattr(doctor, "live_checks", live_checks)
    return calls


def test_doctor_prints_the_checks_and_a_summary_without_a_model_call(tmp_path, canned_doctor):
    r = rig(tmp_path)
    r.run("/doctor")
    assert "claude found" in r.said and "fix: start Docker Desktop" in r.said
    assert r.said.rstrip().endswith("2 checks: 0 failed, 1 to look at.")
    assert canned_doctor == {"run": 1, "live": 0} and r.asked == []


def test_doctor_live_asks_first_and_declining_makes_no_call(tmp_path, canned_doctor):
    r = rig(tmp_path)
    r.run("/doctor --live")
    assert len(r.asked) == 1 and "13k-20k tokens" in r.asked[0]
    assert "Skipped the live calls." in r.said and canned_doctor["live"] == 0


def test_doctor_live_runs_the_calls_after_a_yes(tmp_path, canned_doctor):
    r = rig(tmp_path)
    r.answer = True
    r.run("/doctor --live")
    assert canned_doctor["live"] == 1 and "live claude" in r.said and "3 checks" in r.said


def test_version(tmp_path, monkeypatch):
    monkeypatch.setattr(services, "version_info", lambda: [("orch", "1.2"), ("claude", "2.1"), ("agy", "0.9")])
    r = rig(tmp_path)
    r.run("/version")
    assert r.said == "orch 1.2\nclaude: 2.1\nagy: 0.9\n"


def test_sandbox_check_uses_the_same_service_as_the_one_shot_command(tmp_path):
    r = rig(tmp_path, repo_options={"sandbox": "off"})
    r.run("/repo demo")
    r.run("/sandbox check")
    assert "WARNING" in r.said and "Nothing to check" in r.said
    r.run("/sandbox test")
    while r.shell.controller.active:  # a job: the refusal arrives from the worker
        r.shell.controller.wait(0.05)
        r.shell.controller.pump()
    assert "sandbox: off" in r.said  # a repo without a sandbox has nothing to test there; the refusal comes from the service
    r.run("/sandbox fix")
    assert "say /sandbox check or /sandbox test" in r.said
    r.run("/sandbox")
    assert "needs check|test" in r.said
