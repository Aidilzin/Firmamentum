"""The full-screen shell in one process: the real loop, controller and application, keys from a pipe, and a terminal emulator to look
at. What needs a real console (the exits, Ctrl+Break) is in tests/tty/test_tty_fullscreen.py."""

import statistics
import sys
import threading
import time
from pathlib import Path

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.output.vt100 import Vt100_Output

from orch.shell import dispatch
from orch.shell import fullscreen as mod
from orch.shell.blocks import MAX_BLOCKS
from orch.shell.controller import Job
from shell_helpers import _one_thread_at_a_time, make_session, no_real_cli  # noqa: F401

sys.path.insert(0, str(Path(__file__).parent / "tty"))
pytest.importorskip("pyte")
pytestmark = pytest.mark.usefixtures("no_real_cli")


@pytest.fixture(autouse=True)
def no_version_calls(monkeypatch):
    """`/version` asks the installed CLIs for theirs; these tests use it only as a quick command."""
    monkeypatch.setattr("orch.versions.cli_version", lambda name: "0.0-test")

UP, DOWN, PGUP, PGDN, CTRL_HOME, CTRL_END = "\x1b[A", "\x1b[B", "\x1b[5~", "\x1b[6~", "\x1b[1;5H", "\x1b[1;5F"
CTRL_C, CTRL_D, ESC = "\x03", "\x04", "\x1b"
WHEEL_UP = "\x1b[<64;10;5M"


class Emulator:
    """A pyte screen as the output of prompt_toolkit."""

    encoding = "utf-8"

    def __init__(self, rows, cols):
        import pyte
        from harness import Screen

        self.screen = Screen(cols, rows)
        self.stream = pyte.Stream(self.screen)
        self.raw, self.lock, self.wrote_at = "", threading.Lock(), 0.0

    def write(self, data):
        with self.lock:
            self.raw += data
            self.stream.feed(data)
            self.wrote_at = time.perf_counter()

    def flush(self):
        pass

    def isatty(self):
        return True

    def fileno(self):
        raise OSError

    @property
    def rows(self):
        with self.lock:
            return [r.rstrip() for r in self.screen.display]

    @property
    def text(self):
        return "\n".join(self.rows).rstrip()


class Full:
    """Runs the shell on a thread of its own, as the main thread does in the real thing."""

    def __init__(self, tmp_path, pipe, rows=24, cols=80, begin=None, adapter=None, **kw):
        from orch.shell.loop import CappedFileHistory
        from orch.shell.state import ShellSession

        self.size = [rows, cols]
        self.pipe, self.term = pipe, Emulator(rows, cols)
        self.term.write("old text")
        output = Vt100_Output(self.term, lambda: Size(*self.size), term="xterm", default_color_depth=ColorDepth.TRUE_COLOR)
        self.shell = ShellSession(make_session(tmp_path, **kw))
        if adapter:
            self.shell.get_adapter = adapter
        self.left: list[tuple[int, str]] = []
        self.full = mod.FullScreen(self.shell, CappedFileHistory(self.shell.history_path), output, pipe, exit_now=self._exit)
        self.code, self.error = None, None
        self.begin = begin or (lambda console: (self.shell.start_transcript(), console.line("welcome")))
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _exit(self, code):
        self.left.append((code, self.term.text))  # the process ends here in the real thing
        self.full.app.exit()

    def _run(self):
        try:
            self.code = self.full.run(self.begin)
        except BaseException as e:  # noqa: BLE001
            self.error = e

    def keys(self, *texts):
        for t in texts:
            self.pipe.send_text(t)

    def see(self, what, timeout=10.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            text = self.term.text
            if what(text) if callable(what) else what in text:
                return text
            time.sleep(0.01)
        raise AssertionError(f"never saw {what!r}:\n{self.term.text}\n{self.error!r}")

    def gone(self, what):
        return self.see(lambda text: what not in text)

    def box_row(self):
        return next(i for i, r in enumerate(self.term.rows) if "| >" in r)

    def ended(self, timeout=10):
        self.thread.join(timeout)
        assert not self.thread.is_alive(), self.term.text
        return self.code


@pytest.fixture
def full(tmp_path, monkeypatch):
    monkeypatch.setattr(mod.signal, "signal", lambda *a: None)  # not the main thread here
    made = []
    with create_pipe_input() as pipe:
        _one_thread_at_a_time(pipe)

        def start(**kw):
            made.append(Full(tmp_path, pipe, **kw))
            made[-1].see("> type / for commands")
            made[-1].see("welcome")
            return made[-1]

        yield start
        for f in made:
            f.full._on_screen(f.full._ended)
            f.thread.join(10)
            assert f.error is None or isinstance(f.error, getattr(f, "expects", ())), f.error


def lines(console, n, start=0):
    for i in range(start, start + n):
        console.line(f"line {i}")


def on_loop(f, what):
    """Run `what` on the loop thread, as a command does."""
    done = threading.Event()
    pump = f.full.remote.pump

    def once():
        f.full.remote.pump = pump
        what()
        done.set()
        return pump()

    f.full.remote.pump = once
    assert done.wait(5)


# ---- the screen ----


def test_it_opens_its_own_screen_and_gives_the_old_one_back_with_a_closing_line(full):
    f = full()
    assert "old text" not in f.term.text
    f.keys("/version\r/exit\r")
    assert f.ended() == 0
    assert f.term.rows[0].startswith("old text") and "orch closed | 2 commands" in f.term.text
    assert "welcome" not in f.term.text and "type / for commands" not in f.term.text


def test_the_box_stays_in_its_place_while_output_scrolls_above(full):
    f = full()
    where = f.box_row()
    assert where == 24 - 3  # the frame's middle row, its lower edge, the status row
    for i in range(3):
        f.keys("/help\r")
        f.see(lambda text, i=i: f.full.remote.view.taken == i + 1 and f.full.remote.view.prompt)
        assert f.box_row() == where
    on_loop(f, lambda: lines(f.full.console, 60))
    f.see("line 59")
    assert f.box_row() == where and "line 59" in f.term.rows[where - 2]


def test_text_typed_in_one_burst_after_enter_is_kept(full):
    f = full()
    f.keys("/version\rabc")
    f.see("> abc")
    f.keys(UP)  # and the line is in the history
    f.see("> /version")


def test_the_view_stays_when_you_scrolled_up_and_only_a_submitted_line_moves_it(full):
    f = full(begin=lambda c: (lines(c, 100), c.line("welcome")))
    f.keys(PGUP)
    f.see("line 70")
    f.gone("welcome")
    before = f.term.rows[: f.box_row() - 1]
    on_loop(f, lambda: lines(f.full.console, 30, 100))
    f.keys("\r")  # Enter with an empty box
    time.sleep(0.4)
    assert f.term.rows[: f.box_row() - 1] == before
    f.keys("/version\r")
    f.see("line 129")
    f.keys(CTRL_HOME)
    f.see("line 0\n")
    f.keys(CTRL_END)
    f.see("line 129")
    f.keys(WHEEL_UP)
    f.see(lambda text: f.full.pane.spot is not None)


def test_the_menu_opens_above_the_box(full):
    f = full()
    where = f.box_row()
    f.keys("/st")
    f.see("/status")
    rows = f.term.rows
    assert f.box_row() == where and any("> /status" in r for r in rows[: where - 1])
    f.keys(ESC)
    f.gone("/status")


def test_theme_restyles_what_is_already_there(full):
    f = full(env={}, begin=lambda c: (c.demon("reviewer", "looks fine"), c.line("welcome")))
    f.see("looks fine")

    def colour(text):
        row = next(i for i, r in enumerate(f.term.rows) if text in r)
        return f.term.screen.buffer[row][f.term.rows[row].index(text)].fg

    before = colour("looks fine")
    f.keys("/theme light\r")
    f.see(lambda text: colour("looks fine") != before)
    assert before == "e6e9f5" and colour("looks fine") == "1f2340"


def test_clear_empties_the_view_only(full):
    f = full()
    f.keys("/version\r")
    f.see("orch ")
    path = f.shell.transcript.path
    f.keys("/clear\r")
    f.gone("welcome")
    assert f.box_row() == 21 and "\x1b[3J" not in f.term.raw
    assert "/version" in path.read_text(encoding="utf-8")


def test_a_resize_is_drawn_at_once(full):
    f = full(begin=lambda c: (lines(c, 50), c.line("welcome")))
    with f.term.lock:
        f.term.screen.resize(16, 50)
    f.size[:] = [16, 50]
    f.see(lambda text: f.box_row() == 13)
    assert "welcome" in f.term.rows[11 - 0] or "welcome" in f.term.text


# ---- questions ----


def asks(answers):
    return lambda shell, cmd, console, confirm: answers.append(confirm("Remove it?")) or True


def test_a_question_takes_the_box_and_gives_back_what_was_half_typed(full, monkeypatch):
    answers = []
    gate = threading.Event()
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "version", lambda *a: gate.wait(10) and asks(answers)(*a))
    f = full()
    f.keys("/version\r")
    f.see("running /version")
    f.keys("half a li")
    f.see("> half a li")
    gate.set()
    f.see("Remove it? [y/N]")
    f.keys("y\r")
    f.see("> half a li")
    assert answers == [True]
    f.see("Remove it? [y/N] y")


def test_enter_ctrl_c_and_ctrl_d_say_no_and_do_not_move_the_view(full, monkeypatch):
    answers = []
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "version", asks(answers))
    f = full(begin=lambda c: (lines(c, 100), c.line("welcome")))
    for i, key in enumerate(["\r", CTRL_C, CTRL_D]):
        f.keys("/version\r")
        f.see(lambda text: "+ Remove it? [y/N]" in text)
        f.keys(PGUP)
        f.see(lambda text: f.full.pane.spot is not None)
        f.keys(key)
        f.see("type / for commands")
        assert answers == [False] * (i + 1) and f.full.pane.spot is not None
        f.keys(CTRL_END)


# ---- when the loop does not answer ----


def test_a_long_command_is_named_and_lines_typed_meanwhile_are_counted(full, monkeypatch):
    gate = threading.Event()
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "doctor", lambda *a: gate.wait(20))
    f = full()
    f.keys("/doctor\r")
    f.see("running /doctor . 0:0")
    f.keys("/version\r/repo\r")
    f.see("2 lines waiting")
    gate.set()
    f.gone("running /doctor")
    f.see("demo")


def test_a_stuck_loop_says_so_and_the_third_ctrl_c_still_leaves(full, monkeypatch):
    f = full()
    gate, seen = threading.Event(), threading.Event()
    on_loop(f, lambda: f.full.loop.controller.start(Job("run", lambda ctx: ctx.cancel.wait(20) and seen.set())))
    f.see(lambda text: f.full.remote.view.box.job_active)
    f.full.remote.pump = lambda: gate.wait(30)
    f.see("orch is not answering . 0:02 . Ctrl-C 3 times to quit")
    f.keys("hello\r")
    f.see("1 line waiting")
    f.keys(CTRL_C, CTRL_C)
    f.see("Ctrl-C 1 time to quit")
    f.keys(CTRL_C)
    f.see(lambda text: f.left)
    code, screen = f.left[0]
    assert code == 130 and seen.is_set() and screen.startswith("old text") and mod.STOPPING in screen and "not answering" not in screen
    gate.set()


def test_an_error_in_the_loop_is_raised_after_the_old_screen_is_back(full, monkeypatch):
    f = full()
    f.expects = ZeroDivisionError
    monkeypatch.setattr("orch.shell.repl.parse_line", lambda *a: 1 / 0)
    f.keys("/help\r")
    f.ended()
    assert isinstance(f.error, ZeroDivisionError) and f.term.text.startswith("old text")


def test_an_error_of_the_screen_ends_the_job_and_is_raised(full, monkeypatch):
    f = full()
    f.expects = ZeroDivisionError
    seen = threading.Event()
    on_loop(f, lambda: f.full.loop.controller.start(Job("run", lambda ctx: ctx.cancel.wait(20) and seen.set())))
    monkeypatch.setattr(f.full.pane, "page", lambda step: 1 / 0)
    f.keys(PGUP)
    f.ended()
    assert isinstance(f.error, ZeroDivisionError) and seen.is_set() and f.term.text.startswith("old text")


def test_what_a_library_prints_lands_in_the_pane(full, monkeypatch):
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "version", lambda *a: print("a stray warning", file=sys.stderr) or True)
    f = full()
    f.keys("/version\r")
    f.see("a stray warning")
    f.keys("/exit\r")
    assert f.ended() == 0


def test_a_failure_before_the_first_frame_is_told_apart(tmp_path, monkeypatch):
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.output import DummyOutput
    from orch.shell.state import ShellSession

    monkeypatch.setattr(mod.Pane, "window", lambda *a: 1 / 0)
    with create_pipe_input() as pipe, pytest.raises(mod.NoFullScreen, match="division"):
        mod.run_full(ShellSession(make_session(tmp_path)), lambda c: None, InMemoryHistory(), input=pipe, output=DummyOutput())


def test_run_shell_opens_inline_and_says_why_when_full_screen_cannot_start(tmp_path, monkeypatch):
    from prompt_toolkit.output import DummyOutput
    from orch.shell import run_shell

    said = []
    monkeypatch.setattr(mod, "run_full", lambda *a, **kw: (_ for _ in ()).throw(mod.NoFullScreen("no such screen")))
    with create_pipe_input() as pipe:
        pipe.send_text("/exit\r")
        assert run_shell(make_session(tmp_path), input=pipe, output=DummyOutput(), write=said.append, show_home=False, full=True) == 0
    assert said[0] == "Full-screen mode could not start (no such screen); this is inline mode.\n" and "orch closed" in said[-1]


# ---- what the inline box can do still works here ----


def test_history_search_and_the_cheat_sheet(full):
    f = full()
    f.keys("/version\r", "/repo\r")
    f.see("demo")
    f.keys("\x12", "vers")
    f.see("> /version")
    f.keys("\x03")
    f.see("type / for commands")
    f.keys("?")
    f.see("Ctrl+")
    assert f.box_row() == 21


def test_the_editor_gets_the_old_screen_and_its_text_comes_back(full):
    f = full()
    during = []
    f.full.box.run_editor = lambda *a, **kw: during.append(f.term.text) or 0
    f.keys("some text", "\x07")
    f.see(lambda text: during and "> some text" in text and "welcome" in text)
    assert during[0].startswith("old text") and "type / for commands" not in during[0]


def test_dragging_says_how_to_select(full):
    f = full()
    f.keys("\x1b[<0;10;5M", "\x1b[<32;14;5M")
    f.see("Shift+drag selects, Enter copies")
    f.keys("\x1b[<0;14;5m")


def test_lines_typed_during_a_run_are_queued_and_up_takes_the_newest_back(full):
    f = full()
    gate = threading.Event()
    on_loop(f, lambda: f.full.loop.controller.start(Job("run", lambda ctx: gate.wait(20))))
    f.see(lambda text: f.full.remote.view.box.job_active)
    f.keys("/runs\r")
    f.see("queued 1: /runs")
    f.see(lambda text: f.full.remote.view.box.queue_waits)
    f.keys(UP)
    f.see("> /runs  ")
    assert f.full.loop.controller.queue == []
    f.keys("\r")
    f.see(lambda text: f.full.remote.view.box.queue_waits)
    gate.set()
    f.see("(no runs)")


def test_the_bell_and_the_title_are_written_by_the_screen(full):
    f = full()
    f.see(lambda text: "orch" in f.term.screen.title)
    on_loop(f, f.full.console.bell)
    f.see(lambda text: "\x07" in f.term.raw.replace(f"{f.term.screen.title}\x07", ""))


@pytest.mark.parametrize("cols", [45, 30])
def test_a_narrow_window_keeps_the_box(full, cols):
    f = full(cols=cols, rows=12, begin=lambda c: (lines(c, 30), c.line("welcome")))
    assert f.box_row() == 9 and "line 29" in f.term.text
    f.keys("/st")
    f.see("> /status")
    assert f.box_row() == 9


# ---- speed ----


def test_typing_is_fast_with_a_full_log(full):
    """From the key to the drawn character, with 2,000 blocks: the target is 30 ms for half of them and 60 ms for 95%."""
    f = full()
    on_loop(f, lambda: lines(f.full.console, MAX_BLOCKS))
    f.see(f"line {MAX_BLOCKS - 1}")
    took = []
    for i in range(40):
        want = "> " + "x" * (i + 1)
        start = time.perf_counter()
        f.keys("x")
        while want not in f.term.text:
            assert time.perf_counter() - start < 5, f.term.text
            time.sleep(0.0005)
        took.append((f.term.wrote_at - start) * 1000)
        time.sleep(0.01)
    took.sort()
    print(f"key to screen: median {statistics.median(took):.1f} ms, 95% {took[37]:.1f} ms", file=sys.__stdout__)
    assert statistics.median(took) < 50, took
