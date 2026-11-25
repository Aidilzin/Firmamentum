"""The welcome card as plain text: pure function in, rendered with a fixed width."""

from orch.shell.console import ShellConsole
from orch.shell.welcome import WelcomeData, welcome_card, welcome_data
from orch.shell.state import ShellSession
from orch.theme import Theme
from shell_helpers import drive, make_session

DATA = WelcomeData(repo="demo", path=r"C:\projects\demo", tokens_5h=698_000)


def render(data, theme, columns):
    return ShellConsole(lambda: theme, width=columns).render(welcome_card(data, theme, columns))


def test_card_80_columns_unicode_rounded():
    out = render(DATA, Theme("dark", color=False), 80).splitlines()
    assert out[0].startswith("╭") and out[0].endswith("╮") and out[-1].startswith("╰") and out[-1].endswith("╯")
    assert len({len(line) for line in out}) == 1 and len(out[0]) == 64  # a box of one width, capped at 64
    text = "\n".join(out)
    for word in ("orch · Firmamentum v2", r"demo  C:\projects\demo", "docker", "698k tokens", "Laplace", "Descartes", "/help for commands"):
        assert word in text


def test_card_square_and_ascii_corners():
    assert render(DATA, Theme("dark", color=False, rounded=False), 80).startswith("┌")
    ascii_out = render(DATA, Theme("dark", color=False, ascii_=True), 80)
    assert ascii_out.startswith("+--") and "╭" not in ascii_out and "✦" not in ascii_out and "* orch" in ascii_out


def test_card_sandbox_off_and_config_error():
    off = render(WelcomeData(repo="demo", sandbox_off=True), Theme("dark", color=False), 80)
    assert "off" in off
    bad = render(WelcomeData(config_error="bad yaml\nmore"), Theme("dark", color=False), 80)
    assert "bad yaml" in bad and "more" not in bad and "sandbox" not in bad


def test_long_path_is_cut_from_the_left():
    out = render(WelcomeData(repo="demo", path="C:\\" + "x" * 100 + r"\end"), Theme("dark", color=False), 80)
    assert "…" in out and r"\end" in out and all(len(line) <= 64 for line in out.splitlines())


def test_narrow_card_has_no_border_and_glyphs_only():
    out = render(DATA, Theme("dark", color=False), 50)
    assert "╭" not in out and "│" not in out and "Laplace" not in out
    assert "✦ ◎ ◆ ↺ ✚" in out and "698k tokens" in out


def test_colour_card_uses_the_line_colour_for_the_border():
    out = render(DATA, Theme("dark"), 80)
    assert "\x1b[" in out and "38;2;59;66;102" in out  # #3B4266, the palette's line


def test_the_shell_prints_the_card_instead_of_the_home_screen(tmp_path):
    said = drive(make_session(tmp_path), "/exit\r", show_home=True)
    text = "".join(said)
    assert "+---" in text and "Firmamentum" in text and "/help for commands" in text and "try" not in text


def test_welcome_data_reads_the_session(tmp_path):
    s = make_session(tmp_path)
    s.set_repo("demo")
    d = welcome_data(ShellSession(s))
    assert d.repo == "demo" and d.path.endswith("proj") and not d.sandbox_off


def test_ascii_mode_has_no_non_ascii_character_anywhere_in_the_shell_look(tmp_path):
    from orch.shell.menu import menu_rows
    from orch.shell.toolbar import Activity, ToolbarData, status_row, toolbar_text
    from prompt_toolkit.completion import Completion

    t = Theme("dark", color=False, ascii_=True)
    long_path = WelcomeData(repo="demo", path="C:\\" + "x" * 100)
    texts = [render(DATA, t, 80), render(long_path, t, 80), render(DATA, t, 50)]
    data = ToolbarData("demo", run_id="20261121T155612Z-x", run_status="done", tokens_5h=5, sandbox_off=True, cooldowns=("claude:sonnet until 18:00",))
    for width in (200, 80, 40):
        texts.append("".join(s for _, s in status_row(data, None, t, width, 0.0)))
        texts.append("".join(s for _, s in status_row(data, Activity("builder", "building s2", 0.0), t, width, 3.0)))
    texts.append("".join(s for _, s in toolbar_text(data, t)))
    comps = [Completion(f"/c{i}", -1, display_meta="m") for i in range(12)]
    texts += ["".join(s for _, s in row) for row in menu_rows(comps, 3, 100, t)]
    shell = ShellSession(make_session(tmp_path))
    from orch.shell.loop import farewell_text

    texts.append(farewell_text(shell, 2))
    for text in texts:
        assert text.isascii(), text
