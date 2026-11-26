"""`orch --continue`: per-repo sessions, the fallback outside every repo, what is shown again and what is carried forward."""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from orch.shell import transcript as tr
from orch.shell.transcript import Transcript
from shell_helpers import RUN_ID, TWO, drive, make_run, make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

T0 = datetime(2026, 11, 20, 18, 42, 0, tzinfo=timezone.utc)


def session_in(tmp_path, folder=None, repos=TWO):
    """A session whose folder is `folder` under tmp_path (a configured repo, or the root, which is in none)."""
    for name in repos.values():
        (tmp_path / name).mkdir(exist_ok=True)
    return make_session(tmp_path, repos, cwd=tmp_path / folder if folder else tmp_path)


def files(tmp_path):
    return sorted((tmp_path / tr.DIR_NAME).glob("*.jsonl"))


def texts(path):
    return [r["text"] for r in map(json.loads, path.read_text(encoding="utf-8").splitlines()[1:]) if "text" in r]


def newest_file(tmp_path, repo):
    return next(f for f in reversed(files(tmp_path)) if json.loads(f.read_text(encoding="utf-8").splitlines()[0])["repo"] == repo)


def earlier(tmp_path, repo, lines, minutes=0, run=None):
    """Write an earlier session straight into the transcript folder."""
    t = Transcript.start(tmp_path / tr.DIR_NAME, repo, {}, T0 + timedelta(minutes=minutes), 5)
    for kind, text in lines:
        t.add(kind, text, T0)
    if run:
        t.run(run)
    return t


def go(session, keys="/exit\r", **kw):
    farewell: list[str] = []
    said = drive(session, keys, farewell=farewell, continue_session=True, **kw)
    return "".join(said), farewell


# ---- inside a repo ----


def test_inside_a_repo_the_newest_session_of_that_repo_is_shown_again(tmp_path):
    drive(session_in(tmp_path, "proj"), "/runs\r/cooldowns\r/exit\r")
    said, _ = go(session_in(tmp_path, "proj"))
    assert "Continuing the newest session of repo demo." in said
    assert "resumed: session of" in said and re.search(r"repo demo, last \d+ lines", said)
    assert "> /runs" in said and "> /cooldowns" in said and "(no runs)" in said


def test_sessions_are_per_repo_and_the_other_repos_lines_stay_away(tmp_path):
    drive(session_in(tmp_path, "proj"), "/cooldowns\r/exit\r")
    drive(session_in(tmp_path, "proj2"), "/runs\r/exit\r")
    said, _ = go(session_in(tmp_path, "proj"))
    assert "> /cooldowns" in said and "> /runs" not in said and "repo demo" in said
    said, _ = go(session_in(tmp_path, "proj2"))
    assert "> /runs" in said and "> /cooldowns" not in said and "repo other" in said


def test_a_repo_with_no_earlier_session_starts_new_with_a_notice(tmp_path):
    drive(session_in(tmp_path, "proj"), "/cooldowns\r/exit\r")
    said, _ = go(session_in(tmp_path, "proj2"))
    assert "No earlier session for repo other. Starting a new one." in said and "resumed" not in said and "/cooldowns" not in said


def test_the_lines_shown_are_the_last_fifty(tmp_path):
    earlier(tmp_path, "demo", [("echo", f"/c{i}") for i in range(80)])
    said, _ = go(session_in(tmp_path, "proj"))
    assert "last 50 lines" in said and "> /c79" in said and "> /c30" in said and "> /c29" not in said


# ---- outside every repo ----


def test_outside_every_repo_the_newest_session_overall_is_continued_and_the_repo_is_named(tmp_path):
    earlier(tmp_path, "demo", [("echo", "/cooldowns")], minutes=0)
    earlier(tmp_path, "other", [("echo", "/runs")], minutes=5)
    s = session_in(tmp_path, None)
    said, farewell = go(s)
    assert "This folder is in no configured repo, so continuing the newest session overall, in repo other." in said
    assert "> /runs" in said and "> /cooldowns" not in said
    assert s.repo().name == "other"  # the shell really moved there
    assert "Continuing the newest session of" not in said


def test_a_repo_that_is_not_configured_any_more_starts_new(tmp_path):
    earlier(tmp_path, "ghost", [("echo", "/runs")])
    said, _ = go(session_in(tmp_path, None))
    assert "ghost, which is not available any more. Starting a new one." in said and "> /runs" not in said


def test_nothing_at_all_to_continue(tmp_path):
    said, _ = go(session_in(tmp_path, None))
    assert "No earlier session. Starting a new one." in said


# ---- the current run ----


def test_the_current_run_comes_back(tmp_path):
    make_run(tmp_path, run_id="20261101T000000Z-old")
    make_run(tmp_path, run_id=RUN_ID)  # the newest by name
    earlier(tmp_path, "demo", [("echo", "/use x")], run="20261101T000000Z-old")
    _, farewell = go(session_in(tmp_path, "proj"))
    assert "last run 20261101T0000" in farewell[0]  # not the newest run: the one the session had made current


def test_a_run_that_is_gone_falls_back_to_the_newest_with_a_notice(tmp_path):
    make_run(tmp_path, run_id=RUN_ID)
    earlier(tmp_path, "demo", [("echo", "/use x")], run="20260101T000000Z-deleted")
    said, farewell = go(session_in(tmp_path, "proj"))
    assert "Run 20260101T000000Z-deleted no longer exists" in said and "20261121T1556" in farewell[0] and RUN_ID not in farewell[0]


# ---- what is carried forward ----


def test_the_new_transcript_carries_the_shown_lines_and_marks_the_resume_and_the_chain_continues(tmp_path):
    drive(session_in(tmp_path, "proj"), "/cooldowns\r/exit\r")
    go(session_in(tmp_path, "proj"), "/runs\r/exit\r")
    second = newest_file(tmp_path, "demo")
    body = texts(second)
    assert any(t.startswith("resumed: session of") for t in body) and "/cooldowns" in body and "/runs" in body
    assert body.index("/cooldowns") < body.index("/runs")  # the old lines first, then the new ones
    said, _ = go(session_in(tmp_path, "proj"))  # a third session sees both
    assert "> /cooldowns" in said and "> /runs" in said


def test_the_replay_itself_is_not_recorded_twice(tmp_path):
    drive(session_in(tmp_path, "proj"), "/cooldowns\r/exit\r")
    go(session_in(tmp_path, "proj"))
    body = texts(newest_file(tmp_path, "demo"))
    assert body.count("/cooldowns") == 1 and not any("Continuing the newest session" in t for t in body)


def test_the_never_store_rules_still_hold_for_a_continued_session(tmp_path):
    earlier(tmp_path, "demo", [("out", "token: sk-ant-api03-AbCdEfGhIjKlMnOp"), ("echo", "/answer s1 hunter2")])
    go(session_in(tmp_path, "proj"))
    assert "hunter2" not in "".join(f.read_text(encoding="utf-8") for f in files(tmp_path))
    assert "sk-ant-api03" not in "".join(f.read_text(encoding="utf-8") for f in files(tmp_path))


def test_a_shell_without_continue_does_not_replay_anything(tmp_path):
    drive(session_in(tmp_path, "proj"), "/cooldowns\r/exit\r")
    said = "".join(drive(session_in(tmp_path, "proj"), "/exit\r"))
    assert "resumed" not in said and "> /cooldowns" not in said


def test_transcripts_off_says_so_and_writes_nothing(tmp_path):
    (tmp_path / "proj").mkdir()
    s = make_session(tmp_path, TWO, cwd=tmp_path / "proj", ui={"keep_transcript": False})
    said, _ = go(s)
    assert "Transcripts are off" in said and files(tmp_path) == []
