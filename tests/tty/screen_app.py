"""A small full-screen application inside `Terminal`, to test that every way out gives the terminal back. Run by restore_probe.py."""

import os
import signal
import sys

from prompt_toolkit.application import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.output.defaults import create_output

from orch.shell.terminal import Terminal

out = create_output()
kb = KeyBindings()
terminal = Terminal(out)


@kb.add("q")
def _(event):
    event.app.exit(result=0)


@kb.add("e")
def _(event):
    event.app.exit(exception=RuntimeError("the app failed"))


@kb.add("x")
def _(event):  # leaves at once, without the application's own cleanup, in the middle of an update
    out.write_raw("\x1b[?2026h\x1b[31mhalf a frame")
    terminal.restore()
    terminal.restore()
    os._exit(130)


def on_break(*_):
    terminal.restore()
    os._exit(130)


signal.signal(signal.SIGBREAK, on_break)
app = Application(Layout(Window(FormattedTextControl("APP IS UP"))), key_bindings=kb, output=out, full_screen=True, mouse_support=True)
code = 1
try:
    with terminal:
        out.set_title("app title")
        code = app.run()
except RuntimeError as e:
    print(f"Error: {e}", flush=True)
sys.exit(code)
