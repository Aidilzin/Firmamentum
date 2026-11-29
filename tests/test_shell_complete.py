"""OrchCompleter: what Tab offers for every kind of argument. Pure calls, no terminal."""

import os

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory

from orch.shell import complete
from orch.shell.complete import OrchCompleter, split_words
from shell_helpers import RUN_ID, drive, make_run, make_session, no_real_cli, rig  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

OLD, NEW = "20261120T000000Z-old", "20261122T000000Z-new"
STEPS = {
    "s1": {"status": "awaiting_approval", "stage": "approval", "rule": "protected", "title": "Touch config", "tokens": 0},
    "s2": {"status": "done", "title": "Add tests", "tokens": 0},
    "s3": {"status": "needs_input", "title": "Pick a name", "question": "which?", "tokens": 0},
}


@pytest.fixture
def r(tmp_path):
    make_run(tmp_path, run_id=OLD, status="done")
    make_run(tmp_path, run_id=NEW, status="paused", steps=STEPS)
    make_run(tmp_path, "proj2", run_id="20261121T000000Z-elsewhere", status="failed")
    rg = rig(tmp_path)
    rg.run("/repo demo")
    return rg


def comps(r, text):
    c = OrchCompleter(r.shell)
    return list(c.get_completions(Document(text), CompleteEvent()))


def texts(r, text):
    return [c.text for c in comps(r, text)]


def metas(r, text):
    return {c.text: c.display_meta_text for c in comps(r, text)}


# ---- splitting what was typed ----


@pytest.mark.parametrize("text,expected", [
    ("", ([], "", None)),
    ("/ru", ([], "/ru", None)),
    ("/run ", (["/run"], "", None)),
    ("/run fix th", (["/run", "fix"], "th", None)),
    ('/run "two wo', (["/run"], "two wo", '"')),
    ('/run "two words" x', (["/run", "two words"], "x", None)),
    ("/run  a   ", (["/run", "a"], "", None)),
    ("/diff --step=", (["/diff"], "--step=", None)),
])  # fmt: skip
def test_split_words(text, expected):
    assert split_words(text) == expected


# ---- command names and flags ----


def test_a_lone_slash_offers_every_command_and_alias_with_a_note(r):
    got = metas(r, "/")
    assert {"/run", "/status", "/exit", "/quit"} <= set(got)
    assert got["/run"] == "plan and execute a task" and got["/quit"] == "= /exit"


def test_a_command_prefix_narrows_and_ignores_case(r):
    assert set(texts(r, "/st")) == {"/status", "/stop"}
    assert set(texts(r, "/RE")) == {"/resume", "/reject", "/repo"}
    assert {c.start_position for c in comps(r, "/re")} == {-3}  # the whole "/re" is replaced


def test_free_text_and_unknown_commands_offer_nothing(r):
    assert texts(r, "fix the bug") == [] and texts(r, "/nope ") == [] and texts(r, "/nope --") == []


def test_flags_not_used_yet(r):
    assert set(texts(r, "/run x --")) == {"--scout", "--model", "--hidden-tests", "--repo"}
    assert "--scout" not in texts(r, "/run x --scout --")
    assert "--model" in texts(r, "/run x --model planner=sonnet --")  # repeatable
    assert "--hidden-tests" not in texts(r, "/run x --hidden-tests C:\\x --")
    assert texts(r, "/run x --sc") == ["--scout"]
    assert metas(r, "/run x --mo") == {"--model": "role=model"}


# ---- runs, repos, steps ----


def test_runs_newest_first_with_status_and_last(r):
    assert texts(r, "/status ") == ["@last", NEW, OLD]
    assert metas(r, "/status ")[NEW] == "paused"
    assert texts(r, "/status 202611") == [NEW, OLD]
    assert texts(r, "/status 20261122") == [NEW]
    assert texts(r, "/use @") == ["@last"]
    assert texts(r, "/exec ") == ["@last", NEW, OLD]


def test_the_repo_flag_changes_which_runs_are_offered(r):
    assert texts(r, "/status --repo other ") == ["@last", "20261121T000000Z-elsewhere"]
    assert texts(r, "/status --repo=other 2026") == ["20261121T000000Z-elsewhere"]


def test_repo_names(r):
    assert texts(r, "/repo ") == ["demo", "other"] and texts(r, "/repo o") == ["other"]
    assert texts(r, "/status --repo ") == ["demo", "other"]
    assert metas(r, "/repo d")["demo"].endswith("proj")


def test_only_the_steps_that_wait_for_that_command(r):
    assert texts(r, "/approve ") == ["s1"] and texts(r, "/reject ") == ["s1"]
    assert texts(r, "/answer ") == ["s3"]
    assert texts(r, "/diff --step ") == ["s1", "s2", "s3"]
    assert metas(r, "/approve ")["s1"] == "awaiting_approval | Touch config"
    assert texts(r, "/diff --step s") == ["s1", "s2", "s3"] and texts(r, "/diff --step s2") == ["s2"]


def test_steps_of_a_run_without_steps_offer_nothing(r):
    r.run(f"/use {OLD}")
    r.shell.invalidate()
    assert texts(r, "/approve ") == []


def test_free_text_after_the_step_offers_nothing(r):
    assert texts(r, "/answer s3 wh") == [] and texts(r, "/run fix th") == [] and texts(r, '/plan "fix th') == []


def test_no_positional_beyond_the_last_one(r):
    assert texts(r, "/status a ") == [] and texts(r, "/exit ") == []


# ---- models ----


def test_role_keys_then_models(r):
    assert texts(r, "/model ") == [f"{x}=" for x in ("planner", "scout", "builder", "reviewer", "repair")]
    assert texts(r, "/run x --model pl") == ["planner="]
    models = texts(r, "/run x --model planner=")
    assert models and all(m.startswith("planner=") for m in models)
    assert texts(r, "/run x --model planner=zzz") == []
    assert set(texts(r, "/run x --model=builder=")) == {m.replace("planner=", "builder=") for m in models}
    assert texts(r, "/model reset ") == [f"{x}=" for x in ("planner", "scout", "builder", "reviewer", "repair")]  # rest_text: more may follow
    assert metas(r, "/model s")["scout="] == "Brillouin"


# ---- closed sets ----


@pytest.mark.parametrize("text,expected", [
    ("/ask --agent ", ["claude", "agy"]),
    ("/ask --agent a", ["agy"]),
    ("/cooldowns ", ["claude", "agy"]),
    ("/theme ", ["dark", "light", "mono", "high-contrast"]),
    ("/theme L", ["light"]),
    ("/ascii o", ["on", "off"]),
    ("/usage --window ", ["30m", "5h", "24h", "7d"]),
    ("/usage --window 2", ["24h"]),
    ("/sandbox ", ["check", "test"]),
    ("/sandbox c", ["check"]),
])  # fmt: skip
def test_closed_word_sets(r, text, expected):
    assert texts(r, text) == expected


def test_help_offers_commands_but_not_aliases(r):
    assert set(texts(r, "/help re")) == {"resume", "reject", "repo"}
    assert set(texts(r, "/help /ru")) == {"run", "runs"}
    assert "quit" not in texts(r, "/help ") and "exit" in texts(r, "/help ")


# ---- paths ----


def test_directories_for_hidden_tests(r, tmp_path):
    (tmp_path / "hidden-a").mkdir()
    (tmp_path / "hidden-b").mkdir()
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    typed = str(tmp_path / "hid")
    got = texts(r, f"/run x --hidden-tests {typed}")
    assert sorted(got) == ["den-a", "den-b"] or sorted(got) == ["hidden-a", "hidden-b"]
    assert texts(r, f"/exec --hidden-tests {tmp_path}{os.sep}fil") == []  # a file is not a directory
    assert texts(r, f'/run x --hidden-tests "{typed}') != []  # inside an open quote too


# ---- the cache and robustness ----


def test_run_lists_are_read_once_inside_the_ttl(r, monkeypatch):
    calls = []
    real = complete.list_runs
    monkeypatch.setattr(complete, "list_runs", lambda p: calls.append(p) or real(p))
    now = [0.0]
    c = OrchCompleter(r.shell, clock=lambda: now[0])
    for text in ("/status ", "/status 2", "/use 20261122"):
        list(c.get_completions(Document(text), CompleteEvent()))
    assert len(calls) == 1
    now[0] = complete.CACHE_TTL_S + 1
    list(c.get_completions(Document("/status "), CompleteEvent()))
    assert len(calls) == 2


def test_a_failing_read_gives_no_suggestions_and_no_error(r, monkeypatch):
    monkeypatch.setattr(complete, "list_runs", lambda p: (_ for _ in ()).throw(OSError("disk")))
    assert texts(r, "/status ") == []
    assert texts(r, "/") != []  # the command names do not need the disk


def test_a_config_that_cannot_be_read_still_completes_command_names(tmp_path):
    from orch.session import Session
    from orch.shell.state import ShellSession

    bad = tmp_path / "bad.yaml"
    bad.write_text("not: [valid", encoding="utf-8")
    shell = ShellSession(Session(config_path=bad, cwd=tmp_path, env={}, db_path=tmp_path / "usage.db"))
    c = OrchCompleter(shell)
    assert [x.text for x in c.get_completions(Document("/sta"), CompleteEvent())] == ["/status"]
    list(c.get_completions(Document("/status "), CompleteEvent()))  # must simply not raise
    assert list(c.get_completions(Document("/repo "), CompleteEvent())) == []


# ---- auto-suggest, through the real loop ----


def test_the_right_arrow_accepts_the_grey_suggestion_from_history(tmp_path):
    s = make_session(tmp_path, {"demo": "proj", "other": "proj2"})
    FileHistory(str(tmp_path / "shell_history")).store_string("/runs --repo other")
    # the suggestion is computed after the typing is seen, so Right must arrive later than "/ru"
    said = drive(s, [(0.0, "/ru"), (1.0, "\x1b[C"), (0.5, "\r/exit\r")])
    assert said == ["(no runs)\n"]  # it ran "/runs --repo other"
