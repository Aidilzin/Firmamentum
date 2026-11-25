"""ShellConsole: rich to ANSI with the current theme, untrusted text made safe, and nothing else printing."""

import re
from pathlib import Path

from rich.text import Text

from orch.shell.console import ShellConsole, safe
from orch.theme import Theme

ESC = "\x1b"


def make(theme: Theme, width: int = 60):
    out: list[str] = []
    holder = {"theme": theme}
    return ShellConsole(lambda: holder["theme"], write=out.append, width=width), out, holder


def test_dark_and_light_give_truecolor_codes():
    c, out, _ = make(Theme("dark", ascii_=True))
    c.print(Text("hi", style="#7AA2F7"))
    assert "38;2;122;162;247" in out[0] and out[0].endswith("\n")
    c2, out2, _ = make(Theme("light", ascii_=True))
    c2.line("hi", "laplace")
    assert "38;2;46;94;170" in out2[0]


def test_no_color_writes_no_escape_at_all():
    c, out, _ = make(Theme("dark", color=False, ascii_=True))
    c.print(Text("hi", style="#7AA2F7"))
    c.line("warn", "warning")
    c.error("bad")
    assert all(ESC not in s for s in out) and out[2] == "Error: bad\n"


def test_the_theme_is_read_on_every_print():
    c, out, holder = make(Theme("dark", ascii_=True))
    c.line("a", "laplace")
    holder["theme"] = Theme("light", ascii_=True)
    c.line("a", "laplace")
    assert out[0] != out[1]


def test_a_terminal_escape_in_untrusted_text_is_shown_not_obeyed():
    c, out, _ = make(Theme("dark", color=False, ascii_=True))
    c.line("diff \x1b]0;pwned\x07 and \x1b[2J and \x9b31m")
    assert ESC not in out[0] and "\x07" not in out[0] and "\x9b" not in out[0]
    assert "^[" in out[0] and "^G" in out[0] and "\\x9b" in out[0]


def test_a_plain_str_is_untrusted_and_markup_is_not_interpreted():
    c, out, _ = make(Theme("dark", color=False, ascii_=True))
    c.print("[bold]x[/bold] \x1b[31m")
    assert out[0] == "[bold]x[/bold] ^[[31m\n"


def test_crlf_is_a_line_end_but_a_lone_cr_is_marked():
    assert safe("a\r\nb\rc\td") == "a\nb^Mc\td"
    assert safe("\x7f") == "^?"


def test_several_renderables_print_one_per_line():
    c, out, _ = make(Theme("dark", color=False, ascii_=True))
    c.print(Text("a"), Text("b"), "", "c")
    assert out[0] == "a\nb\n\nc\n"


def test_a_renderable_built_by_orch_is_cleaned_too():
    from rich.console import Group

    c, out, _ = make(Theme("dark", color=False, ascii_=True))
    c.print(Text("title \x1b[2J end"), Group(Text("in a group \x1b]0;x\x9b"), Text("ok")))
    assert ESC not in out[0] and "\x9b" not in out[0]
    assert "title ^[[2J end" in out[0] and "in a group ^[]0;x\\x9b" in out[0]


def test_colour_survives_the_cleaning():
    c, out, _ = make(Theme("dark", ascii_=True))
    c.print(Text("hi", style="#7AA2F7"))
    assert "38;2;122;162;247" in out[0]


def test_ascii_theme_glyphs_reach_the_screen():
    c, out, _ = make(Theme("dark", color=False, ascii_=True))
    c.line(c.theme.demon_glyph("builder") + " Maxwell")
    assert out[0] == "# Maxwell\n"


def test_lines_joins_with_newlines_and_wraps_to_the_width():
    c, out, _ = make(Theme("dark", color=False, ascii_=True), width=20)
    c.lines(["one", "two"])
    assert out[0] == "one\ntwo\n"
    c.line("word " * 12)
    assert all(len(row) <= 20 for row in out[1].splitlines())


FORBIDDEN = re.compile(r"(?<![\w.])print\(|typer\.echo|sys\.std(out|err)|\bConsole\(|print_formatted_text|\binput\(")


def test_nothing_in_the_shell_package_prints_except_the_console():
    root = Path(__file__).resolve().parents[1] / "src" / "orch" / "shell"
    offenders = []
    for f in sorted(root.glob("*.py")):
        if f.name == "console.py":
            continue
        for n, row in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if not row.lstrip().startswith("#") and FORBIDDEN.search(row):
                offenders.append(f"{f.name}:{n}: {row.strip()}")
    assert offenders == []


def test_echo_is_a_blank_line_then_a_dim_mark_and_the_text():
    c, out, _ = make(Theme("dark", color=False))
    c.echo("/status")
    assert out == ["\n› /status\n"]
    c2, out2, _ = make(Theme("dark", color=False, ascii_=True))
    c2.echo("x")
    assert out2 == ["\n> x\n"]


def test_echo_uses_its_own_sink_when_given_and_makes_control_characters_visible():
    said, echoed = [], []
    c = ShellConsole(lambda: Theme("dark", color=False, ascii_=True), write=said.append, width=60, echo_write=echoed.append)
    c.echo("a\x1b[31mb")
    assert said == [] and echoed == ["\n> a^[[31mb\n"]


def test_demon_line_has_glyph_and_name_and_hangs_wrapped_text():
    c, out, _ = make(Theme("dark", color=False, ascii_=True), width=30)
    c.demon("builder", "one two three four five six seven eight nine ten")
    lines = out[0].splitlines()
    assert lines[0].startswith("# Maxwell  one two") and len(lines) > 1
    assert all(line.startswith(" " * 10) for line in lines[1:])  # wrapped text hangs under the text, not under the name
    c2, out2, _ = make(Theme("dark"), width=60)
    c2.demon("planner", "hi")
    assert "38;2;122;162;247" in out2[0]  # Laplace's colour


def test_clearing_the_screen_sends_erase_then_home_and_never_clears_the_scrollback():
    import io

    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output.vt100 import Vt100_Output

    from orch.shell.console import CLEAR_AND_HOME, clear_visible_screen

    raw = io.StringIO()
    with create_app_session(output=Vt100_Output(raw, lambda: Size(24, 80), term="xterm", enable_cpr=False)):
        clear_visible_screen()
    assert raw.getvalue() == CLEAR_AND_HOME == "\x1b[2J\x1b[H"
    assert "3J" not in raw.getvalue()
