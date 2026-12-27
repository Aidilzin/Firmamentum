from orch.shell.console import ShellConsole
from orch.shell.inputbox import ResizeWatch
from orch.theme import Theme


def test_a_changed_width_asks_for_one_repaint_after_it_has_held_still():
    w = ResizeWatch(debounce=0.15)
    assert not w.poll(100, 0.0)  # the first width is only remembered
    assert not w.poll(90, 1.0)  # changed: wait
    assert not w.poll(80, 1.1)  # changed again: the wait starts over
    assert not w.poll(80, 1.2)
    assert w.poll(80, 1.26)
    assert not w.poll(80, 2.0)  # once


def test_back_to_the_first_width_still_repaints_and_a_question_holds_it_back():
    w = ResizeWatch()
    w.poll(100, 0.0)
    w.poll(50, 1.0)
    assert not w.poll(100, 1.5, ready=False)  # a [y/N] question is open
    assert w.poll(100, 1.7)  # closed, and 150 ms since the last change: now


def test_the_terminal_saying_it_resized_counts_even_at_the_same_width():
    w = ResizeWatch()
    w.poll(100, 0.0)
    w.touch(1.0)
    assert w.poll(100, 1.2)


def test_repaint_clears_then_prints_the_newest_blocks_that_fit_at_the_current_width():
    out: list[str] = []
    cleared: list[int] = []
    c = ShellConsole(lambda: Theme("dark", color=False, ascii_=True), write=out.append, width=40, clear=lambda: cleared.append(len(out)))
    for i in range(10):
        c.line(f"block {i}")
    c.echo("/status")
    shown = len(out)
    c.repaint(rows=5)
    assert cleared == [shown]  # cleared first, then the blocks
    again = "".join(out[shown:])
    assert "/status" in again and "block 9" in again and "block 0" not in again
    assert len(c.log) == 11  # nothing was logged twice


def test_reset_clears_pending_resize_debounce_without_forgetting_width():
    w = ResizeWatch(debounce=0.15)
    assert not w.poll(100, 0.0)
    assert not w.poll(80, 1.0)  # dirty, debounce not elapsed yet
    assert w.reset() is True  # reports that a resize was pending
    assert w.reset() is False  # second reset sees clean state
    assert not w.poll(80, 2.0)  # same width does not repaint again
    assert not w.poll(90, 2.1)  # a real new width change still triggers after debounce
    assert w.poll(90, 2.3)


def test_reset_on_box_close_repaints_only_on_normal_return_and_skips_plain_questions(tmp_path):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from orch.shell.complete import OrchCompleter
    from orch.shell.inputbox import InputBox
    from orch.shell.state import ShellSession
    from shell_helpers import make_session

    shell = ShellSession(make_session(tmp_path))
    repaints: list[int] = []
    console = ShellConsole(lambda: shell.session.theme, write=lambda _: None, width=80, clear=lambda: repaints.append(1))
    console.line("hello")
    box = InputBox(shell, InMemoryHistory(), OrchCompleter(shell))
    box.console = console

    # 1. Normal return with pending resize (before debounce fires): repaints immediately and clears dirty
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        box.resize.poll(100, 0.0)
        box.resize.poll(80, 1.0)  # resized, debounce not elapsed
        pipe.send_text("hi\r")
        pipe.close()
        assert box.read() == "hi"
    assert len(repaints) == 1
    assert not box.resize.dirty
    assert not box.resize.poll(80, 5.0)  # next poll at the new width does not double-repaint

    # 2. Raising return (Ctrl-D / EOFError) with pending resize: resets debounce, never repaints
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        box.resize.poll(70, 6.0)
        pipe.send_text("\x04")
        pipe.close()
        try:
            box.read()
        except EOFError:
            pass
    assert len(repaints) == 1  # no repaint on exception
    assert not box.resize.dirty

    # 3. [y/N] question box (plain=True) closing preserves dirty so the next normal box still repaints
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        box.resize.poll(60, 7.0)
        pipe.send_text("n\r")
        pipe.close()
        assert box.read(plain=True, title="Continue? [y/N]") == "n"
    assert len(repaints) == 1  # not repainted during/after question
    assert box.resize.dirty  # held back for the next normal box


def test_reset_on_job_end_repaints_pending_resize(tmp_path, monkeypatch):
    import threading

    from orch.shell import inputbox as ib_mod
    from orch.shell.controller import Job
    from orch.shell.loop import run_shell
    from shell_helpers import make_session

    created: list[ib_mod.InputBox] = []
    real_init = ib_mod.InputBox.__init__

    def capture_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(ib_mod.InputBox, "__init__", capture_init)

    clears: list[int] = []
    done = threading.Event()
    calls = 0

    def fake_read(self, mark=None, *, title="", plain=False):
        nonlocal calls
        calls += 1
        if calls == 1:
            # Start a job, simulate a resize before debounce fires, then wait for the job to finish
            self.shell.controller.start(Job(label="ask", work=lambda ctx: (done.set(), "ok")[1]))
            done.wait(timeout=5)
            self.resize.poll(100, 0.0)
            self.resize.poll(80, 1.0)  # dirty, debounce not elapsed
            # Next loop iteration's pump_job(in_box=False) will finish the job and repaint
            return ""
        return "/exit"

    monkeypatch.setattr(ib_mod.InputBox, "read", fake_read)

    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe:
        pipe.close()
        run_shell(make_session(tmp_path), input=pipe, output=DummyOutput(), write=lambda _: None, show_home=False, clear=lambda: clears.append(1))

    assert len(clears) == 1  # job end triggered the pending resize repaint
    assert not created[0].resize.dirty
    assert not created[0].resize.poll(80, 5.0)  # next poll does not double-repaint


def test_reset_on_job_end_inside_box_repaints_via_tick(tmp_path, monkeypatch):
    """Job ends while the box is open: `_tick` calls `pump_job(in_box=True)` and repaints inside `in_terminal`."""
    import threading
    import time

    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from orch.shell import inputbox as ib_mod
    from orch.shell.controller import Job
    from orch.shell.loop import run_shell
    from shell_helpers import _one_thread_at_a_time, make_session

    created: list[ib_mod.InputBox] = []
    real_init = ib_mod.InputBox.__init__

    def capture_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        self.resize = ResizeWatch(debounce=60.0)  # huge debounce so ONLY job-end reset can trigger repaint
        created.append(self)

    monkeypatch.setattr(ib_mod.InputBox, "__init__", capture_init)

    started = threading.Event()
    release = threading.Event()
    clears: list[int] = []

    errors: list[BaseException] = []

    def feed(pipe):
        try:
            try:
                # Wait until the box is open, then start a job, trigger a resize, let the job end while box stays open
                deadline = time.monotonic() + 5
                while not created and time.monotonic() < deadline:
                    time.sleep(0.02)
                box = created[0]
                box.shell.controller.start(Job(label="ask", work=lambda ctx: (started.set(), release.wait(5), "ok")[2]))
                started.wait(timeout=5)
                box.resize.poll(100, 0.0)
                box.resize.poll(80, 1.0)  # dirty; 60 s debounce will NOT elapse
                release.set()  # job ends while InputBox.read() / _tick() is open
                deadline = time.monotonic() + 5
                while not clears and time.monotonic() < deadline:
                    time.sleep(0.05)
            finally:  # whatever happened above: without these run_shell() waits for ever
                release.set()
                pipe.send_text("/exit\r")
                pipe.close()
        except BaseException as e:  # noqa: BLE001 - raised again on the test's own thread
            errors.append(e)

    with create_pipe_input() as pipe:
        _one_thread_at_a_time(pipe)
        t = threading.Thread(target=feed, args=(pipe,), daemon=True)
        t.start()
        run_shell(make_session(tmp_path), input=pipe, output=DummyOutput(), write=lambda _: None, show_home=False, clear=lambda: clears.append(1))
        t.join(timeout=5)

    if errors:
        raise errors[0]
    assert len(clears) == 1  # `_tick` -> `pump_job(in_box=True)` repainted on job end
    assert not created[0].resize.dirty
    assert not created[0].resize.poll(80, 5.0)  # next poll does not double-repaint


def test_reset_on_shell_exit_clears_pending_resize_without_repainting(tmp_path, monkeypatch):
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from orch.shell import inputbox as ib_mod
    from orch.shell.loop import run_shell
    from shell_helpers import make_session

    created: list[ib_mod.InputBox] = []
    real_init = ib_mod.InputBox.__init__

    def capture_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(ib_mod.InputBox, "__init__", capture_init)

    def fake_read(self, mark=None, *, title="", plain=False):
        self.resize.poll(100, 0.0)
        self.resize.poll(75, 1.0)  # pending resize right as the shell exits
        return "/exit"

    monkeypatch.setattr(ib_mod.InputBox, "read", fake_read)

    clears: list[int] = []
    with create_pipe_input() as pipe:
        pipe.close()
        run_shell(make_session(tmp_path), input=pipe, output=DummyOutput(), write=lambda _: None, show_home=False, clear=lambda: clears.append(1))

    assert clears == []  # exiting the shell never clears/repaints the screen
    assert not created[0].resize.dirty


def test_cleared_text_stays_away_after_a_resize_and_the_transcript_keeps_it(tmp_path):
    from orch.shell import transcript as tr
    from shell_helpers import rig

    r = rig(tmp_path)
    r.shell.start_transcript()
    r.console._get_transcript = lambda: r.shell.transcript
    r.console.line("before the clear")
    path = r.shell.transcript.path
    saved = path.read_bytes()
    r.run("/clear")
    assert path.read_bytes() == saved  # /clear writes nothing to the transcript and takes nothing out
    r.console.line("after the clear")
    r.console.repaint(rows=20)  # what a resize does
    assert r.said.count("after the clear") == 2 and "before the clear" not in r.said
    assert [text for _, text in tr.load(path).lines] == ["before the clear", "after the clear"]
