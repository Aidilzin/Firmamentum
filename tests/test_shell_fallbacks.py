"""The look when the terminal is limited: square corners (classic console), ASCII, NO_COLOR and narrow widths."""

import pytest

from orch.session import Session
from shell_helpers import make_config, make_session, no_real_cli, type_into_box  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


def unicode_session(tmp_path, env=None):
    cfg = make_config(tmp_path)
    s = Session(config_path=cfg, cwd=tmp_path, db_path=tmp_path / "usage.db", ascii_=False, env=env or {"NO_COLOR": "1", "WT_SESSION": "x"})
    s.set_repo("demo")
    return s


def test_the_classic_console_gets_square_corners_in_the_box_and_the_card(tmp_path, monkeypatch):
    monkeypatch.setattr("orch.theme.console_has_rounded_corners", lambda env, platform=None: False)
    _, screen, raw = type_into_box(unicode_session(tmp_path), "", final="\x03")
    assert screen[0].startswith("┌") and screen[0].endswith("┐") and screen[2].startswith("└") and screen[2].endswith("┘")
    assert "╭" not in raw and "─" in screen[0] and screen[1].startswith("│ ›")  # only the corners change


def test_ascii_menu_has_no_unicode_at_all(tmp_path):
    _, screen, raw = type_into_box(make_session(tmp_path), "/", final="\x03", wait=0.8)
    assert any(line.strip().startswith("> /status") for line in screen)
    assert all(ord(ch) < 128 for ch in "".join(screen))
    assert not any(ch in raw for ch in "›…╭╮╰╯─│✦◎◆↺✚·↑")


def test_no_colour_menu_uses_bold_and_a_marker_never_a_colour_or_a_background(tmp_path):
    _, screen, raw = type_into_box(unicode_session(tmp_path), "/", final="\x03", wait=0.8)
    assert "38;2;" not in raw and "48;" not in raw and "\x1b[7m" not in raw  # no foreground colour, no background, no reverse video
    assert any(line.strip().startswith("› /status") for line in screen)  # the marker still tells which row is chosen


def test_colour_menu_has_no_background_either(tmp_path):
    _, _, raw = type_into_box(unicode_session(tmp_path, env={"WT_SESSION": "x"}), "/", final="\x03", wait=0.8)
    assert "38;2;" in raw and "48;2;" not in raw and "\x1b[7m" not in raw


def test_a_narrow_terminal_keeps_the_box_the_menu_and_the_repo(tmp_path):
    _, screen, _ = type_into_box(unicode_session(tmp_path), "/st", final="\x03", size=(24, 50), wait=0.8)
    assert all(len(line) <= 50 for line in screen)
    assert screen[0].startswith("╭") and screen[0].endswith("╮") and len(screen[0]) == 50
    assert any(line.strip().startswith("› /status") for line in screen)
    assert all("the full status" not in line for line in screen)  # descriptions go under 60 columns
    _, idle, _ = type_into_box(unicode_session(tmp_path), "", final="\x03", size=(24, 50))
    assert "repo demo" in idle[3] and "cooldowns" not in idle[3] and len(idle[3]) <= 50


def test_a_very_small_terminal_does_not_crash(tmp_path):
    result, screen, _ = type_into_box(unicode_session(tmp_path), "ab", size=(10, 20))
    assert result == "ab" and all(len(line) <= 20 for line in screen)
