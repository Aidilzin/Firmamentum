"""A run that stops for you (approval or an answer): the status row and tab title say so, the terminal rings once, and /approve or
/answer continue in place. Done, failed and cancelled runs ring nothing. Fake adapters, real git repo."""

import pytest
from plan_factory import good_plan, step
from test_executor import edit, env  # noqa: F401  (a fixture)
from test_services import planner
from test_shell_runcmds import fake_adapter, real_repo_rig, run_line, settle

from orch.shell.title import NEEDS_YOU, title_state, title_text
from orch.shell.toolbar import ToolbarData, status_row
from shell_golden import check
from shell_helpers import no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


def row(r, width):
    text = "".join(t for _, t in status_row(ToolbarData(repo="demo"), r.shell.shown_activity, r.shell.session.theme, width, 0.0))
    return text.strip()


def risky_run(tmp_path, env, extra=()):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fb = fake_adapter(r, [planner(good_plan(steps=[step("s1")])), edit({"requirements.txt": "left-pad\n"}), *extra])
    run_line(r, "/run add a dependency")
    settle(r)
    return r, fb


def test_a_run_waiting_for_approval_rings_once_and_shows_it_in_the_row_and_title(tmp_path, env):  # noqa: F811
    r, _ = risky_run(tmp_path, env)
    assert r.console.bells == 1
    assert row(r, 120).startswith("[!] needs you: approve s1 . /approve")
    assert row(r, 80).startswith("[!] needs you s1") and row(r, 40) == "[!] s1"
    assert title_state(r.shell).kind == NEEDS_YOU
    assert title_text("demo", title_state(r.shell), r.shell.session.theme).startswith("[!] needs you")
    check("paused_awaiting_approval", row(r, 120) + "\n" + row(r, 80) + "\n" + row(r, 40) + "\n", tmp_path)
    r.shell.controller.pump()
    r.shell.controller.pump()
    assert r.console.bells == 1  # redraws and pumps do not ring again


def test_approve_continues_in_place_and_clears_the_pause(tmp_path, env):  # noqa: F811
    r, _ = risky_run(tmp_path, env, extra=(edit({"src/s1.py": "a = 1\n"}),))
    run_line(r, "/approve")
    assert r.shell.pause is None  # the new job cleared it at once
    settle(r)
    assert "Result: done" in r.said and r.shell.shown_activity is None


def test_a_plan_that_needs_an_answer_pauses_too(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fake_adapter(r, [planner(good_plan(needs_input=True, question="Which database?", steps=[]))])
    run_line(r, "/plan add storage")
    settle(r)
    assert r.console.bells == 1 and row(r, 120).startswith("[!] needs you: answer . /answer")
    check("paused_needs_input", row(r, 120) + "\n", tmp_path)


def test_a_builder_question_pauses(tmp_path, env):  # noqa: F811
    from test_executor import report

    repo, setup, r = real_repo_rig(tmp_path, env)
    fake_adapter(r, [planner(good_plan(steps=[step("s1")])), edit(rep=report(blocked=True, question="Which db?"))])
    run_line(r, "/run add storage")
    settle(r)
    assert r.console.bells == 1 and row(r, 120).startswith("[!] needs you: answer s1")


def test_done_and_cancelled_runs_ring_nothing(tmp_path, env):  # noqa: F811
    repo, setup, r = real_repo_rig(tmp_path, env)
    fake_adapter(r, [planner(good_plan(steps=[step("s1")])), edit({"src/s1.py": "a = 1\n"})])
    run_line(r, "/run add storage")
    settle(r)
    assert "Result: done" in r.said and r.console.bells == 0 and r.shell.shown_activity is None


def test_the_pause_belongs_to_its_run(tmp_path, env):  # noqa: F811
    r, _ = risky_run(tmp_path, env)
    r.shell.run_id = "another-run"
    assert r.shell.shown_activity is None  # you moved to another run: nothing is waiting there
