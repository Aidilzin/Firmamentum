"""Helpers for the shell tests: a tmp config, a Session, and a loop driven by a pipe with no terminal."""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager

import pytest
import yaml
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Char, Screen, WritePosition
from prompt_toolkit.output import DummyOutput

from orch import versions
from orch.adapters import antigravity, claude_code
from orch.adapters.process import ProcessOutput
from orch.config import default_config_path
from orch.session import Session
from orch.shell import run_shell
from orch.shell.console import ShellConsole
from orch.shell.controller import RunController
from orch.shell.dispatch import dispatch
from orch.shell.parse import parse_line
from orch.shell.registry import REGISTRY
from orch.shell.state import ShellSession


@pytest.fixture
def no_real_cli(monkeypatch):
    """A shell test can never spend quota: both real adapters raise if they reach a process. `/version` and `/doctor` get a
    made-up version instead of asking the installed CLIs."""

    def boom(*a, **kw):
        raise AssertionError("a shell test tried to start a real CLI")

    monkeypatch.setattr(claude_code, "run_process", boom)
    monkeypatch.setattr(antigravity, "run_process", boom)
    # the function's own default runner: doctor.py holds on to the function itself, so replacing its name would not reach doctor
    monkeypatch.setattr(versions.cli_version, "__defaults__", (lambda *a, **kw: ProcessOutput(stdout="0.0-test", returncode=0),))
    monkeypatch.setattr("orch.doctor.run_process", lambda *a, **kw: ProcessOutput(not_found=True))  # `claude auth status`


def make_config(tmp_path, repos: dict[str, str] | None = None, repo_options: dict | None = None, ui: dict | None = None, top: dict | None = None):
    """A config.yaml in tmp_path; `repos` maps a name to a folder name made under tmp_path."""
    data = yaml.safe_load((default_config_path().parent / "config.yaml").read_text(encoding="utf-8"))
    repos = {"demo": "proj"} if repos is None else repos
    data["repos"] = {}
    for name, folder in repos.items():
        (tmp_path / folder).mkdir(exist_ok=True)
        data["repos"][name] = {"path": folder, "test_command": "pytest -q", **(repo_options or {})}
    if ui:
        data["ui"] = {**data.get("ui", {}), **ui}
    data.update(top or {})  # top-level keys such as `review: off`
    f = tmp_path / "config.yaml"
    f.write_text(yaml.safe_dump(data), encoding="utf-8")
    return f


def make_session(tmp_path, repos: dict[str, str] | None = None, cwd=None, repo_options: dict | None = None, ui: dict | None = None, top: dict | None = None, **kw) -> Session:
    cfg = make_config(tmp_path, repos, repo_options, ui, top)
    kw.setdefault("env", {"NO_COLOR": "1"})  # plain text, so a test can compare what was printed
    return Session(config_path=cfg, cwd=cwd or tmp_path, db_path=tmp_path / "usage.db", ascii_=True, **kw)


EOF_GRACE_S = 2.0  # how long the reader has to leave after the last key before typing() closes the pipe


def _one_thread_at_a_time(pipe) -> None:
    """A test types from its own thread while prompt_toolkit's key-flush timer reads the same, unlocked, key parser."""
    lock = threading.RLock()

    def locked(method):
        def call(*args):
            with lock:
                return method(*args)

        return call

    for name in ("send_text", "read_keys", "flush_keys", "close"):
        setattr(pipe, name, locked(getattr(pipe, name)))


@contextmanager
def typing(feed, last=lambda pipe: None, first: str = "", close: bool = True):
    """A pipe to read keys from while a side thread types: it runs `feed(pipe)`, then `last(pipe)` whatever happened, so a reader
    is never left waiting for a key that a failed step did not send. `first` is typed before the thread starts.

    With `close`, running out of input is EOF, read as Ctrl-D: the pipe is closed when the `with` body has not ended EOF_GRACE_S after
    the last key. Not at once: prompt_toolkit 3.0.53 raises when its key-flush timer reads an Enter from a closed pipe. Pass False
    when what the last key started may take longer. An error in the thread is raised here when the body has ended."""
    errors: list[BaseException] = []
    left = threading.Event()  # set when the body has ended

    def work() -> None:
        try:
            try:
                try:
                    feed(pipe)
                finally:
                    last(pipe)
            finally:
                if close and not left.wait(EOF_GRACE_S):
                    pipe.close()
        except BaseException as e:  # noqa: BLE001 - raised again on the test's own thread
            errors.append(e)

    with create_pipe_input() as pipe:
        _one_thread_at_a_time(pipe)
        if first:
            pipe.send_text(first)
        typist = threading.Thread(target=work, daemon=True)
        typist.start()
        try:
            yield pipe
        finally:
            left.set()
        typist.join(timeout=5)
    if errors:
        raise errors[0]


def drive(session: Session, keys: str | list[tuple[float, str]], show_home: bool = False, echoes: list[str] | None = None,
          farewell: list[str] | None = None, clear=None, detect=None, continue_session=False, titles: list[str] | None = None, get_adapter=None) -> list[str]:  # fmt: skip
    """Type `keys` (use \r for Enter) into the shell; returns what it wrote, one string per console print. The echoed
    input lines are not in it; pass a list as `echoes` to get them. The closing `orch closed ...` line is not in it either
    (pass `farewell` to get it); `clear` is what the shell calls to clear the screen at launch.
    `keys` may be a list of (seconds to wait first, text) for input that must arrive in steps, as a suggestion needs.
    The pipe is closed after the last key, so running out of input is EOF (like Ctrl-D) and the shell leaves; a test that forgot
    its /exit fails on what it asserts instead of hanging."""
    chunks = [(0.0, keys)] if isinstance(keys, str) else keys
    said: list[str] = []

    def feed(pipe) -> None:
        for delay, text in chunks[1:]:
            time.sleep(delay)
            pipe.send_text(text)

    sink = echoes if echoes is not None else []
    with typing(feed, first=chunks[0][1]) as pipe:
        run_shell(session, input=pipe, output=DummyOutput(), write=said.append, show_home=show_home, echo_write=sink.append, clear=clear, detect=detect, continue_session=continue_session, title_write=titles.append if titles is not None else None, get_adapter=get_adapter)
    if said and said[-1].startswith("orch closed"):
        last = said.pop()
        if farewell is not None:
            farewell.append(last)
    return said


RUN_ID = "20261121T155612Z-fix-the-bug"


def make_run(tmp_path, folder: str = "proj", run_id: str = RUN_ID, status: str = "done", **meta):
    """A stored run with only a meta.json (no git, so the test stays fast)."""
    d = tmp_path / folder / ".orch" / "runs" / run_id
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"status": status, "created": "2026-11-21T15:56:12", **meta}), encoding="utf-8")
    return d


TWO = {"demo": "proj", "other": "proj2"}


class Rig:
    def __init__(self, session: Session):
        self.out: list[str] = []
        self.cleared = 0
        self.asked: list[str] = []
        self.answer = False  # what a [y/N] question gets
        self.shell = ShellSession(session)
        self.console = ShellConsole(lambda: session.theme, write=self.out.append, width=400, clear=self._clear)
        self.shell.controller = RunController(self.console, self.shell)
        self.choice = ""  # what a multiple-choice question gets
        self.shell.choose = lambda q: self.asked.append(q) or self.choice

    def _clear(self):
        self.cleared += 1

    def run(self, text: str) -> bool:
        self.out.clear()
        return dispatch(self.shell, parse_line(text, REGISTRY), self.console, lambda q: self.asked.append(q) or self.answer)

    @property
    def said(self) -> str:
        return "".join(self.out)


def rig(tmp_path, repos=TWO, cwd=None, **kw) -> Rig:
    return Rig(make_session(tmp_path, repos, cwd=cwd, **kw))


def render_container(container, width: int = 80, height: int = 5) -> list[str]:
    """Draw a prompt_toolkit container once, with no terminal, and return its screen as text lines (right-trimmed)."""
    with create_pipe_input() as pipe:
        app = Application(layout=Layout(container), input=pipe, output=DummyOutput())
        with set_app(app):
            screen = Screen(default_char=Char(" "))
            container.write_to_screen(screen, MouseHandlers(), WritePosition(0, 0, width, height), "", False, None)
            return ["".join(screen.data_buffer[y][x].char for x in range(width)).rstrip() for y in range(height)]


def screen_lines(screen, columns: int) -> list[str]:
    rows = max(screen.data_buffer) + 1 if screen.data_buffer else 0
    return ["".join(screen.data_buffer[y][x].char for x in range(columns)).rstrip() for y in range(rows)]


SCREEN_WAIT_S = 2.0


def wait_for_screen(box, timeout_s: float = SCREEN_WAIT_S):
    """The box's last rendered screen. prompt_toolkit has none for a moment during every full redraw, and while it prints
    above the box, so wait for one instead of reading it once."""
    deadline = time.monotonic() + timeout_s
    while True:
        app = getattr(box, "app", None)
        screen = app.renderer.last_rendered_screen if app else None
        if screen is not None:
            return screen
        if time.monotonic() >= deadline:
            raise AssertionError(f"the input box had no rendered screen for {timeout_s:g} s")
        time.sleep(0.01)


def type_into_box(session: Session, typed: str, final: str = "\r", size: tuple[int, int] = (24, 80), setup=None, wait: float = 0.4, plain: bool = False):
    """Open one input box on a pipe, type `typed`, wait until it has drawn, copy its screen, then send `final`.
    Returns (what read() returned or the exception it raised, the screen's lines, the raw output text)."""
    import io

    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output import ColorDepth
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.output.vt100 import Vt100_Output

    from orch.shell.complete import OrchCompleter
    from orch.shell.inputbox import InputBox

    raw = io.StringIO()
    out = Vt100_Output(raw, lambda: Size(*size), term="xterm", default_color_depth=ColorDepth.TRUE_COLOR, enable_cpr=False)
    shots: list[list[str]] = []
    shell = ShellSession(session)
    box = InputBox(shell, InMemoryHistory(), OrchCompleter(shell))
    box.ttimeoutlen = 0.05
    if setup:
        setup(box, shell)

    def feed(pipe) -> None:
        time.sleep(0.2)
        pipe.send_text(typed)
        time.sleep(wait)
        shots.append(screen_lines(wait_for_screen(box), size[1]))

    with typing(feed, last=lambda pipe: pipe.send_text(final)) as pipe, create_app_session(input=pipe, output=out):
        try:
            result = box.read(plain=True) if plain else box.read()
        except BaseException as e:  # KeyboardInterrupt and EOFError are results here
            result = e
    return result, shots[0] if shots else [], raw.getvalue()
