"""Older output is drawn again in the theme of the moment: `/theme` and `/ascii` restyle everything a repaint shows, glyphs included."""

import re

import pytest

from orch.live import Activity, activity_runs
from orch.shell.console import ShellConsole
from orch.shell.draw import Drawn
from orch.shell.cheatsheet import cheat_sheet
from orch.shell.repl import ShellLoop
from orch.shell.welcome import WelcomeData, welcome_card
from orch.theme import Theme
from orch.ui import render_doctor, render_rich, render_stop_panel
from orch.view import StopInfo, build_run_view
from orch.doctor import Check

COLOURS = re.compile(r"\x1b\[[0-9;]*m")
PANEL = re.compile("[╭╮╰╯│]")
META = {"status": "failed", "steps": {"s1": {"title": "One", "status": "done"}, "s2": {"title": "Two", "status": "failed"}}, "request": "x",
        "exec": {"sandbox": "off"}}  # fmt: skip


def say_everything(c: ShellConsole) -> None:
    """One block of every kind the shell can show."""
    data = WelcomeData("demo", r"C:\demo", True, 1234)
    checks = [Check("claude", "ok", "2.1"), Check("agy", "err", "missing", "install it"), Check("repo", "warn", "odd")]
    view, stop = build_run_view(META), StopInfo("failed", "step s2 failed", "it broke", ["orch resume"])
    c.print(Drawn(lambda t, w: welcome_card(data, t, w)))
    c.echo("/run two\nlines")
    c.line("plain")
    c.line("done", "success")
    c.line("strong", "warning", True)
    c.error("bad")
    c.aside("from a stream", "dim")
    c.demon("reviewer", "looks fine")
    c.activity("builder", "Edit", "src/a.py")
    c.activity("ask", "", "", 7)
    c.replay(lambda t: f"{t.sym('line')} resumed", [("echo", "/runs"), ("out", "x")])
    c.print(Drawn(lambda t, w: render_doctor(checks, t)))
    c.print(Drawn(lambda t, w: render_rich(view, t, with_footer=False)))
    c.print(Drawn(lambda t, w: render_stop_panel(stop, "failed", t)))
    c.print(Drawn(lambda t, w: cheat_sheet(t)))


def shown_in(first: Theme, then: Theme) -> tuple[str, str]:
    """What a repaint in `then` draws of blocks that were made in `first`, and what they look like when made in `then`."""
    theme = [first]
    out: list[str] = []
    c = ShellConsole(lambda: theme[0], write=out.append, width=100)
    say_everything(c)
    theme[0] = then
    out.clear()
    c.repaint(1000)
    fresh: list[str] = []
    say_everything(ShellConsole(lambda: then, write=fresh.append, width=100))
    return "".join(out), "".join(fresh)


@pytest.mark.parametrize("then", [Theme("light"), Theme("mono"), Theme("high-contrast"), Theme("dark", ascii_=True), Theme("dark", color=False)],
                         ids=["light", "mono", "high-contrast", "ascii", "no-colour"])  # fmt: skip
def test_every_kind_of_block_is_redrawn_as_if_it_was_made_in_the_new_theme(then):
    again, fresh = shown_in(Theme("dark"), then)
    assert again == fresh


def test_ascii_leaves_no_glyph_of_the_old_output_and_off_brings_them_back():
    again, _ = shown_in(Theme("dark"), Theme("dark", ascii_=True))
    again = "\n".join(line for line in again.split("\n") if line.isascii() or not PANEL.search(line))  # the stop panel has round corners in ASCII too, in inline and one-shot mode alike
    assert again.isascii() and "[ok] claude" in COLOURS.sub("", again)
    back, _ = shown_in(Theme("dark", ascii_=True), Theme("dark"))
    assert "◆ Maxwell" in COLOURS.sub("", back) and "╭" in back and "›" in back


@pytest.mark.parametrize("written", ["approve s2 · /approve", "approve s2 . /approve"])
def test_the_needs_you_row_follows_ascii(written):
    a = Activity("builder", "needs you", 0.0, step_id="s2", state="needs_you", note=written)
    assert "approve s2 . /approve" in activity_runs(a, Theme(ascii_=True), 0.0)[0][0]
    assert "approve s2 · /approve" in activity_runs(a, Theme(), 0.0)[0][0]


def test_the_loops_own_lines_hold_no_glyph(tmp_path):
    from shell_helpers import rig

    r = rig(tmp_path)

    class Box:
        pass

    loop = ShellLoop(r.shell, r.console, Box())
    c = loop.controller
    c.queue, c.stopped_by_you = ["/runs"], True
    loop.drain_queue()
    r.shell.session.set_ascii(False)
    r.out.clear()
    r.console.repaint(100)
    assert "up brings it back" not in r.said and "brings it back" in r.said
