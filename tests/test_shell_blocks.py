from orch.shell.blocks import BlockLog
from orch.shell.console import ShellConsole
from orch.shell.draw import Words
from orch.theme import Theme
from shell_golden import SHELL_GOLDEN_DIR, check
from shell_helpers import rig


def make(**kw):
    out: list[str] = []
    return ShellConsole(lambda: Theme("dark", color=False, ascii_=True), write=out.append, width=60, **kw), out


def test_every_console_method_makes_one_block_of_its_kind():
    c, _ = make()
    c.echo("/status")
    c.line("hello")
    c.lines(["a", "b"])
    c.error("bad")
    c.demon("builder", "working")
    c.replay("-- resumed --", [("echo", "/runs"), ("out", "x")])
    assert [b.kind for b in c.log.blocks] == ["echo", "out", "out", "out", "demon", "replay"]
    assert [b.seq for b in c.log.blocks] == [1, 2, 3, 4, 5, 6]


def test_agent_text_and_replays_are_not_recorded_and_the_demon_keeps_its_role():
    c, _ = make()
    c.demon("reviewer", "looks fine")
    c.replay("h", [])
    c.line("x")
    d, r, o = c.log.blocks
    assert (d.recorded, d.role) == (False, "reviewer")
    assert r.recorded is False
    assert o.recorded is True


def test_private_text_is_shown_but_its_block_is_not_recorded():
    c, out = make()
    with c.private("(diff not stored)"):
        c.line("+ secret")
        with c.private("inner"):
            c.print("more")
    c.line("after")
    assert [b.recorded for b in c.log.blocks] == [False, False, True] and "".join(out) == "+ secret\nmore\nafter\n"


def test_an_error_inside_private_does_not_leave_it_on():
    c, _ = make()
    try:
        with c.private("x"):
            raise ValueError
    except ValueError:
        pass
    c.line("after")
    assert c.log.blocks[-1].recorded


def test_a_block_keeps_what_it_was_made_of_not_the_ansi():
    c, out = make()
    c.line("one\ntwo")
    (b,) = c.log.blocks
    assert b.body == (Words("one\ntwo"),)
    assert out == ["one\ntwo\n"]


def test_the_log_is_capped_and_keeps_the_newest():
    log = BlockLog(limit=3)
    for i in range(5):
        log.add("out", (str(i),))
    assert [b.body[0] for b in log.blocks] == ["2", "3", "4"]
    assert [b.seq for b in log.blocks] == [3, 4, 5]


def test_deferred_text_is_written_at_flush_in_order():
    c, out = make()
    c.defer = True
    c.line("a")
    c.echo("b")
    assert out == []
    assert c.flush() == 2
    assert out[0] == "a\n" and "b" in out[1]
    assert c.flush() == 0


def test_help_list_golden(tmp_path):
    r = rig(tmp_path)
    r.run("/help")
    check("help_list", r.said, tmp_path)


def test_echo_line_golden(tmp_path):
    c, out = make()
    c.echo("/status s2")
    check("echo_line", "".join(out), tmp_path)


def test_repo_list_golden(tmp_path):
    r = rig(tmp_path, cwd=tmp_path / "proj")
    r.run("/repo")
    check("repo_list", r.said, tmp_path)


def test_every_shell_golden_is_pure_ascii():
    bad = {f.name: "".join(sorted({ch for ch in f.read_text(encoding="utf-8") if ord(ch) > 127})) for f in SHELL_GOLDEN_DIR.glob("*.txt")}
    assert not {k: v for k, v in bad.items() if v}
