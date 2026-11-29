"""The input box: its screen (drawn into a Vt100 output kept in memory), its keys and its fallbacks. No real terminal, no CLI."""

import pytest

from orch.session import Session
from shell_helpers import drive, make_config, make_session, no_real_cli, type_into_box  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


def unicode_session(tmp_path, env=None):
    cfg = make_config(tmp_path)
    s = Session(config_path=cfg, cwd=tmp_path, db_path=tmp_path / "usage.db", ascii_=False, env=env if env is not None else {"NO_COLOR": "1", "WT_SESSION": "x"})
    s.set_repo("demo")
    return s


def test_the_box_is_a_rounded_frame_with_the_mark_the_placeholder_and_the_status_row(tmp_path):
    result, screen, _ = type_into_box(unicode_session(tmp_path), "", final="\x03")
    assert isinstance(result, KeyboardInterrupt)
    assert screen[0].startswith("╭") and screen[0].endswith("╮")
    assert screen[1].startswith("│ › type / for commands") and screen[1].endswith("│")
    assert screen[2].startswith("╰") and screen[2].endswith("╯")
    assert "repo demo" in screen[3] and "/ commands" in screen[3]


def test_typed_text_follows_the_mark_and_the_line_is_returned(tmp_path):
    result, screen, _ = type_into_box(unicode_session(tmp_path), "make it so")
    assert result == "make it so"
    assert screen[1].startswith("│ › make it so") and "type /" not in screen[1]


def test_ascii_box_has_plain_borders_and_a_plain_mark(tmp_path):
    _, screen, raw = type_into_box(make_session(tmp_path), "x", final="\x03")
    assert screen[0].startswith("+-") and screen[0].endswith("-+") and screen[1].startswith("| > x")
    assert "╭" not in raw and "›" not in raw


def test_no_colour_codes_under_no_colour_and_colour_codes_otherwise(tmp_path):
    _, _, plain = type_into_box(unicode_session(tmp_path), "", final="\x03")
    assert "38;2;" not in plain
    _, _, colour = type_into_box(unicode_session(tmp_path, env={"WT_SESSION": "x"}), "", final="\x03")
    assert "38;2;59;66;102" in colour  # the palette's line colour on the frame


def test_the_status_row_keeps_the_repo_and_drops_the_rest_on_a_narrow_terminal(tmp_path):
    _, screen, _ = type_into_box(unicode_session(tmp_path), "", final="\x03", size=(24, 40))
    assert "repo demo" in screen[3] and "cooldowns" not in screen[3] and "commands" not in screen[3]
    assert all(len(line) <= 40 for line in screen)


def test_ctrl_c_and_ctrl_d(tmp_path):
    s = make_session(tmp_path)
    assert isinstance(type_into_box(s, "abc", final="\x03")[0], KeyboardInterrupt)
    assert isinstance(type_into_box(s, "", final="\x04")[0], EOFError)
    assert type_into_box(s, "abc", final="\x04\r")[0] == "abc"  # Ctrl-D at the end of a typed line does nothing


def test_a_question_box_shows_its_title_and_no_placeholder(tmp_path):
    def setup(box, shell):
        real = box.read
        box.read = lambda *a, **kw: real(*a, plain=True, title="Spend quota? [y/N]", **kw)

    result, screen, _ = type_into_box(unicode_session(tmp_path), "", final="y\r", setup=setup)
    assert result == "y" and "Spend quota? [y/N]" in screen[0] and "type /" not in screen[1]


def test_confirm_no_and_default_leave_the_quota_unspent(tmp_path):
    said = drive(make_session(tmp_path), "/doctor --live\rn\r/exit\r")
    assert any("[y/N] n" in chunk for chunk in said)
    said = drive(make_session(tmp_path), "/doctor --live\r\r/exit\r")
    assert any("[y/N]" in chunk for chunk in said)


# ---- Ctrl+R history search and the ghost text ----

CTRL_R, CTRL_G = "\x12", "\x07"


def _with_history(*lines):
    def setup(box, shell):
        for line in lines:
            box.history.append_string(line)

    return setup


def test_ctrl_r_replaces_the_status_row_and_enter_puts_the_match_in_the_box(tmp_path):
    from shell_helpers import make_session, type_into_box

    result, screen, _ = type_into_box(make_session(tmp_path), CTRL_R + "sta", final="\r\r", setup=_with_history("/usage", "/status", "/runs"))
    text = "\n".join(screen)
    assert "i-search" in text.lower() and "/ commands" not in text  # the search row took the status row's place
    assert result == "/status"  # the first Enter accepted the search, the second submitted the match
    from shell_golden import check

    check("search_row", "\n".join(line for line in screen if line.strip()) + "\n", tmp_path)


def test_ctrl_g_leaves_the_search_and_keeps_the_line_and_esc_keeps_the_match(tmp_path):
    from shell_helpers import make_session, type_into_box

    result, _, _ = type_into_box(make_session(tmp_path), "x" + CTRL_R + "sta" + CTRL_G, setup=_with_history("/status"))
    assert result == "x"
    result, _, _ = type_into_box(make_session(tmp_path), "x" + CTRL_R + "sta" + "", setup=_with_history("/status"))
    assert result == "/status"


def test_the_newest_match_comes_first(tmp_path):
    from shell_helpers import make_session, type_into_box

    result, _, _ = type_into_box(make_session(tmp_path), CTRL_R + "st", final="\r\r", setup=_with_history("/status old", "/runs", "/status new"))
    assert result == "/status new"


def test_ghost_text_shows_the_rest_of_a_history_line_but_not_in_a_question_box_or_a_search(tmp_path):
    from shell_helpers import make_session, type_into_box

    session = make_session(tmp_path)
    _, screen, _ = type_into_box(session, "/sta", setup=_with_history("/status now"))
    assert "/status now" in "\n".join(screen)  # typed "/sta" plus the grey "tus now"
    _, screen, _ = type_into_box(session, "/sta", setup=_with_history("/status now"), plain=True)
    assert "tus now" not in "\n".join(screen)
