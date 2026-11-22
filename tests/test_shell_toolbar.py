"""The idle toolbar: pure text from a data record, and the 30 s cache behind it."""

import json

import pytest

from orch import budget
from orch.session import Session
from orch.shell.state import GLANCE_TTL_S, ShellSession
from orch.shell.toolbar import ToolbarData, pt_style, short_run_id, toolbar_text
from orch.theme import Theme
from shell_helpers import make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

ASCII = Theme("dark", ascii_=True)
RUN = "20261121T155612Z-fix-the-bug"


def plain(frags) -> str:
    return "".join(t for _, t in frags)


def test_idle_without_a_run():
    assert plain(toolbar_text(ToolbarData("demo"), ASCII)) == "repo demo . run none . 5h 0 . cooldowns none . /help"


def test_the_unicode_theme_uses_the_middle_dot():
    assert " · " in plain(toolbar_text(ToolbarData("demo"), Theme("dark")))


def test_run_status_and_tokens():
    d = ToolbarData("demo", RUN, "done", tokens_5h=698_000)
    assert plain(toolbar_text(d, ASCII)) == "repo demo . run 20261121T1556 done . 5h 698k . cooldowns none . /help"
    assert short_run_id(RUN) == "20261121T1556"


@pytest.mark.parametrize("status,attr", [
    ("done", "success"), ("failed", "error"), ("paused", "warning"), ("awaiting_approval", "warning"),
    ("executing (stale)", "warning"), ("executing", "text"),
])  # fmt: skip
def test_status_colour(status, attr):
    frags = toolbar_text(ToolbarData("demo", RUN, status), ASCII)
    style = next(s for s, t in frags if t == status)
    assert style == pt_style(ASCII, attr)


def test_cooldowns_and_sandbox_off_are_in_the_warning_colour():
    d = ToolbarData("demo", cooldowns=("claude:sonnet until 14:32", "agy:* until 15:00"), sandbox_off=True)
    frags = toolbar_text(d, ASCII)
    text = plain(frags)
    assert "sandbox OFF" in text and "claude:sonnet until 14:32; agy:* until 15:00" in text
    warn = ASCII.hex("warning")
    assert [s for s, t in frags if t == "sandbox OFF"] == [f"fg:{warn} bold"]
    assert [s for s, t in frags if t.startswith("claude:")] == [f"fg:{warn}"]


def test_no_colour_means_no_style_at_all():
    d = ToolbarData("demo", RUN, "failed", cooldowns=("x until 1",), sandbox_off=True)
    styles = {s for s, _ in toolbar_text(d, Theme("dark", color=False, ascii_=True))}
    assert styles <= {"", "bold"}


# ---- the data behind it ----


@pytest.fixture
def counting(monkeypatch):
    calls = {"summary": 0, "cooldowns": 0}

    def summary(since, db_path=None):
        calls["summary"] += 1
        return []

    def cooldowns(now=None, db_path=None):
        calls["cooldowns"] += 1
        return []

    monkeypatch.setattr(budget, "summary", summary)
    monkeypatch.setattr(budget, "active_cooldowns", cooldowns)
    return calls


def make_run(tmp_path, status="done"):
    d = tmp_path / "proj" / ".orch" / "runs" / RUN
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"status": status, "created": "2026-11-21T15:56:12"}), encoding="utf-8")
    return d


def shell_for(tmp_path, clock=lambda: 0.0):
    s = make_session(tmp_path)
    s.set_repo("demo")
    return ShellSession(s, clock=clock)


def test_the_newest_run_and_its_status_come_from_the_repo(tmp_path, counting):
    make_run(tmp_path, "paused")
    data = shell_for(tmp_path).glance()
    assert (data.repo, data.run_id, data.run_status) == ("demo", RUN, "paused")


def test_a_dead_executing_run_shows_stale(tmp_path, counting):
    make_run(tmp_path, "executing")
    assert shell_for(tmp_path).glance().run_status == "executing (stale)"


def test_no_runs_means_no_run(tmp_path, counting):
    data = shell_for(tmp_path).glance()
    assert (data.run_id, data.run_status) == (None, None)


def test_the_queries_run_once_inside_the_ttl_and_again_after_it_or_an_invalidate(tmp_path, counting):
    now = [0.0]
    shell = shell_for(tmp_path, clock=lambda: now[0])
    shell.glance()
    now[0] = GLANCE_TTL_S - 1
    shell.glance()
    assert counting == {"summary": 1, "cooldowns": 1}
    now[0] = GLANCE_TTL_S + 1
    shell.glance()
    assert counting == {"summary": 2, "cooldowns": 2}
    shell.invalidate()
    shell.glance()
    assert counting == {"summary": 3, "cooldowns": 3}


def test_a_broken_usage_db_still_gives_a_toolbar(tmp_path, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(budget, "summary", boom)
    data = shell_for(tmp_path).glance()
    assert data.tokens_5h == 0 and data.repo == "demo"


def test_a_repo_with_sandbox_off_is_flagged_without_asking_docker(tmp_path, counting):
    s = make_session(tmp_path, repo_options={"sandbox": "off"})
    s.set_repo("demo")
    assert ShellSession(s).glance().sandbox_off is True


def test_an_unreadable_config_gives_a_question_mark(tmp_path, counting):
    bad = tmp_path / "bad.yaml"
    bad.write_text("not: [valid", encoding="utf-8")
    shell = ShellSession(Session(config_path=bad, cwd=tmp_path, env={}, db_path=tmp_path / "usage.db"))
    assert shell.glance().repo == "?" and shell.repo_label() == "?"
