"""Live tool calls in a real terminal: they scroll above the box, which stays whole while you type. The job is `/plan` against an
adapter that reports calls until a gate file appears (ORCH_TTY_FAKE=stream), so nothing here guesses how long anything takes."""

import re
import time

import pytest

ESC, CTRL_C = "\x1b", "\x03"
NUMBER = re.compile(r"file_(\d+)\.py")
TYPED = "keep this line"


def streaming(tty, tmp_path, gap="0.2", **kw):
    gate = tmp_path / "gate"
    s = tty(env={"ORCH_TTY_FAKE": "stream", "ORCH_TTY_GATE": str(gate), "ORCH_TTY_GAP": gap}, **kw)
    s.wait_for_prompt()
    s.type("/plan add storage")
    s.send("\r")
    s.wait_for("[y/N]")
    s.send("y\r")
    s.wait_for(NUMBER)
    return s, gate


def until(s, ready, what, timeout=15.0):
    """Poll until `ready()` gives something: a running job redraws all the time, so the screen never settles."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = ready()
        if got:
            return got
        time.sleep(0.05)
    raise s._fail(what, timeout)


def box(s):
    """The screen lines, the input row and the status row, when exactly one box stands whole. Else None."""
    lines = s.lines()
    rows = [i for i, line in enumerate(lines) if line.startswith("│ ›")]
    if len(rows) != 1:
        return None
    i = rows[0]
    whole = 0 < i < len(lines) - 2 and lines[i - 1].startswith("╭") and lines[i + 1].startswith("╰") and lines[i + 2].strip()
    return (lines[: i - 1], lines[i], lines[i + 2]) if whole else None


def standing(s, typed="type / for commands", status=""):
    """Wait until the box stands whole with `typed` in it and `status` under it. It says which part is missing
    when it fails, which `settle()` cannot."""

    def ready():
        got = box(s)
        return got if got and got[1].startswith(f"│ › {typed}") and status in got[2] else None

    return until(s, ready, f"no whole box with {typed!r} over a row with {status!r}")


def newest(s):
    return max((int(n) for n in NUMBER.findall(s.text())), default=-1)


@pytest.mark.parametrize("gap", ["0.2", "0.005"], ids=["steady", "fast"])
def test_a_stream_leaves_the_typed_line_and_the_box_intact(tty, tmp_path, gap):
    s, gate = streaming(tty, tmp_path, gap)
    s.type(TYPED)
    seen = newest(s)
    until(s, lambda: newest(s) > seen, "no call arrived after the typing")  # it really was streaming meanwhile
    above, typed, status = standing(s, TYPED)  # whole, with the last typed letters drawn
    assert typed.startswith(f"│ › {TYPED}") and "Laplace charting" in status
    assert all("│" not in line and "╰" not in line for line in above if NUMBER.search(line))  # no call landed in a box
    gate.touch()
    s.wait_for("Which database?")
    above, _, _ = standing(s, TYPED, "needs you: answer")
    calls = [line for line in above if NUMBER.search(line)]
    assert calls and all(re.fullmatch(r"  ✦ Laplace ▸ (Read|Edit|Grep) src/file_\d+\.py", line) for line in calls)
    if gap == "0.005":
        assert re.search(r"Laplace ▸ \+\d+ more", s.text())  # a burst is summed up


NAMED, BARE = r"  ✦ Laplace ▸ (Read|Edit|Grep) src/file_\d+\.py", r"  ✦ (Read|Edit|Grep) file_\d+\.py"


@pytest.mark.parametrize("cols,line,row", [
    (100, NAMED, r"Laplace charting · .*file_\d+\.py"),
    (80, NAMED, r"Laplace charting · \d+:\d\d"),
    (48, BARE, r"✦ \d+:\d\d"),
], ids=["full", "compact", "minimal"])  # fmt: skip
def test_the_lines_and_the_status_row_fit_the_width(tty, tmp_path, cols, line, row):
    s, gate = streaming(tty, tmp_path, "1.0")  # confirmed at 100 columns: the question does not fit a narrow box
    if cols != 100:
        s.resize(30, cols)

    def fits():
        got = box(s)
        return got if got and re.search(row, got[2]) and any(re.fullmatch(line, x) for x in got[0]) else None

    _, _, status = until(s, fits, f"never saw {line!r} over a row matching {row!r}")
    assert ("file_" in status) == (cols == 100)
    assert ("Laplace" in status) == (cols >= 60)
    gate.touch()
    s.wait_for("Which database?")


@pytest.mark.parametrize("key", [ESC, CTRL_C], ids=["esc", "ctrl-c"])
def test_a_key_stops_a_streaming_job(tty, tmp_path, key):
    s, gate = streaming(tty, tmp_path)
    s.send(key)
    s.wait_for(re.compile("cancelled", re.I))
    _, _, status = standing(s, status="/ commands")  # the idle row is back
    assert "charting" not in status and "stopping" not in status
    seen = newest(s)
    time.sleep(0.6)  # three calls' worth: none may still arrive
    assert newest(s) == seen and s.alive()


def test_reduced_motion_holds_the_marker_still_while_calls_stream(tty, tmp_path):
    s, gate = streaming(tty, tmp_path, config_ui={"reduced_motion": True})
    markers = []

    def sample():
        got = box(s)
        if got and "Laplace charting" in got[2]:
            markers.append(got[2][2])
        return len(markers) >= 12

    until(s, sample, "too few whole status rows")
    assert set(markers) == {"✧"}
    gate.touch()
    s.wait_for("Which database?")


def test_the_transcript_keeps_no_call_and_no_word_of_the_agent(tty, tmp_path):
    s, gate = streaming(tty, tmp_path)
    gate.touch()
    s.wait_for("Which database?")
    standing(s, status="needs you")
    s.type("/exit")
    s.send("\r")
    assert s.wait_exit() == 0
    kept = "".join(p.read_text(encoding="utf-8") for p in (s.local / "orch" / "transcripts").glob("*.jsonl"))
    assert "/plan add storage" in kept  # the transcript was written
    assert "file_" not in kept and "SENTINEL" not in kept and "SENTINEL" not in s.raw


def test_the_screen_settles_once_the_job_is_over(tty, tmp_path):
    s, gate = streaming(tty, tmp_path)
    gate.touch()
    s.wait_for("Which database?")
    s.settle()  # no key was pressed: the box must stop redrawing by itself
    standing(s, status="needs you: answer")


@pytest.mark.parametrize("cols", [48, 40])
def test_the_cost_question_can_be_read_in_a_narrow_window_and_enter_means_no(tty, tmp_path, cols):
    s = tty(env={"ORCH_TTY_FAKE": "stream", "ORCH_TTY_GATE": str(tmp_path / "gate")}, size=(30, cols))
    s.wait_for_prompt()
    s.type("/run add storage")
    s.send("\r")
    s.wait_for("[y/N]")
    s.settle()
    text = " ".join(s.text().split())
    for part in ("Laplace (opus) plans", "Maxwell (sonnet) builds", "Loschmidt (opus) reviews", "About 150k to 300k tokens.",
                 "This plans and builds with the models above and uses plan quota. [y/N]"):  # fmt: skip
        assert part in text
    s.send("\r")
    s.wait_for("Nothing was spent.")
    assert "Laplace ▸" not in s.text()  # no call was made


@pytest.mark.parametrize("keys", ["\x1b", CTRL_C * 3], ids=["esc", "three-ctrl-c"])
def test_every_synchronized_update_is_closed_in_a_real_terminal(tty, tmp_path, keys):
    s, _ = streaming(tty, tmp_path, "0.005")
    s.send(keys)
    s.wait_for(re.compile("cancelled|orch closed", re.I))
    deadline = time.monotonic() + 15
    while s.alive() and time.monotonic() < deadline:  # three Ctrl-C leave at once, or only stop the job if it ended in between
        try:
            s.send("\x04")
        except (EOFError, OSError):
            break
        time.sleep(0.3)
    s.wait_exit()
    marks = re.findall("\x1b\\[\\?2026([hl])", s.raw)
    assert marks and marks == ["h", "l"] * (len(marks) // 2)
