"""The shell writes its transcript: what is recorded, what is replaced by a placeholder, when a new one starts."""

import json

import pytest

from orch import services
from orch.shell import transcript as tr
from orch.shell.console import ShellConsole
from plan_factory import good_plan
from shell_helpers import RUN_ID, TWO, drive, make_run, make_session, no_real_cli, rig  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


def files(tmp_path):
    return sorted((tmp_path / tr.DIR_NAME).glob("*.jsonl"))


def records(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def texts(path, kind=None):
    return [r["text"] for r in records(path)[1:] if "text" in r and (kind is None or r["kind"] == kind)]


def in_demo(tmp_path, **kw):
    s = make_session(tmp_path, **kw)
    s.set_repo("demo")
    return s


def test_a_session_is_recorded_as_typed_lines_and_printed_text_without_the_closing_line(tmp_path):
    drive(in_demo(tmp_path), "/runs\r\r/version\r/exit\r")
    [f] = files(tmp_path)
    assert records(f)[0]["repo"] == "demo" and records(f)[0]["kind"] == "header"
    assert texts(f, "echo") == ["/runs", "/version", "/exit"]
    assert "(no runs)" in texts(f, "out")
    assert not any("orch closed" in t for t in texts(f))
    assert all("\x1b" not in t for t in texts(f))  # plain text


def test_the_current_run_is_recorded(tmp_path):
    make_run(tmp_path)
    drive(in_demo(tmp_path), "/exit\r")
    assert tr.load(files(tmp_path)[0]).run_id == RUN_ID


def test_an_empty_session_leaves_nothing(tmp_path):
    drive(in_demo(tmp_path), "\x04")  # Ctrl-D at once
    assert files(tmp_path) == []


def test_the_text_of_answer_and_ask_and_unclear_yes_no_answers_are_not_stored(tmp_path):
    said = drive(in_demo(tmp_path), "/answer s1 hunter2\r/ask --agent claude my secret\rn\r/doctor --live\rmaybe-not\r/exit\r")  # /ask asks first: `n` answers it
    [f] = files(tmp_path)
    body = f.read_text(encoding="utf-8")
    assert "hunter2" not in body and "my secret" not in body and "maybe-not" not in body
    assert texts(f, "echo")[:2] == ["/answer (text not stored)", "/ask (text not stored)"]
    assert any("[y/N] ?" in t for t in texts(f, "out")) and "maybe-not" not in "".join(said)


def test_a_new_repo_starts_a_new_transcript_for_that_repo(tmp_path):
    drive(make_session(tmp_path, TWO), "/repo demo\r/runs\r/repo other\r/runs\r/exit\r")
    by_repo = {records(f)[0]["repo"]: f for f in files(tmp_path)}
    assert {"demo", "other"} <= set(by_repo)  # and one for the folder the shell opened in, which only saw `/repo demo`
    assert "/runs" in texts(by_repo["demo"], "echo") and "/repo other" in texts(by_repo["demo"], "echo")
    assert "/exit" in texts(by_repo["other"], "echo") and "/exit" not in texts(by_repo["demo"], "echo")


def test_ui_keep_transcript_false_writes_nothing(tmp_path):
    drive(make_session(tmp_path, ui={"keep_transcript": False}), "/runs\r/exit\r")
    assert files(tmp_path) == []


def test_show_and_diff_bodies_are_on_screen_but_not_in_the_transcript(tmp_path, monkeypatch):
    d = make_run(tmp_path)
    (d / "plan.json").write_text(json.dumps(good_plan()), encoding="utf-8")
    monkeypatch.setattr(services, "diff_run", lambda *a, **k: [services.DiffPart("+API_KEY_IN_THE_DIFF = 'x'\n", "# step s1\n")])
    r = rig(tmp_path)
    r.console = ShellConsole(lambda: r.shell.session.theme, write=r.out.append, width=400, transcript=lambda: r.shell.transcript)
    r.run("/repo demo")
    r.run("/show")
    assert "Goal: Add a version command" in r.said
    r.run("/diff --step s1")
    assert "API_KEY_IN_THE_DIFF" in r.said
    body = r.shell.transcript.path.read_text(encoding="utf-8")
    assert "Goal: Add a version command" not in body and "API_KEY_IN_THE_DIFF" not in body
    assert "(plan not stored)" in body and "(diff not stored)" in body and f"Run: {RUN_ID}" in body


def test_what_a_demon_says_is_shown_but_never_recorded(tmp_path):
    r = rig(tmp_path)
    r.console = ShellConsole(lambda: r.shell.session.theme, write=r.out.append, width=100, transcript=lambda: r.shell.transcript)
    r.run("/repo demo")
    r.console.demon("builder", "RAW AGENT TEXT")
    assert "RAW AGENT TEXT" in r.said
    assert "RAW AGENT TEXT" not in r.shell.transcript.path.read_text(encoding="utf-8")


def test_forget_deletes_every_transcript_after_a_yes_and_the_session_goes_on_recording(tmp_path):
    from orch.shell.state import ShellSession  # noqa: F401

    drive(in_demo(tmp_path), "/runs\r/exit\r")
    assert len(files(tmp_path)) == 1
    r = rig(tmp_path)
    r.console = ShellConsole(lambda: r.shell.session.theme, write=r.out.append, width=100, transcript=lambda: r.shell.transcript)
    r.run("/repo demo")
    r.shell.transcript.add("echo", "/something", None)
    r.answer = False
    r.run("/forget")
    before = len(files(tmp_path))
    assert before >= 2
    assert "Kept." in r.said and len(files(tmp_path)) == before and r.asked and "Delete every saved session transcript" in r.asked[0]
    r.answer = True
    r.run("/forget")
    assert f"Deleted {before} saved session transcripts." in r.said
    left = files(tmp_path)
    assert len(left) == 1 and left[0] == r.shell.transcript.path  # a fresh one for the rest of this session
    assert "Deleted" in "".join(texts(left[0]))  # and it records what happens next


def test_forget_with_nothing_saved_does_not_ask(tmp_path):
    r = rig(tmp_path)
    r.shell.close_transcript()
    r.run("/forget")
    assert r.said == "No saved session transcripts.\n" and r.asked == []
