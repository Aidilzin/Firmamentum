"""The input box's style is built once per theme. A new one on every call made prompt_toolkit repaint the whole box on every
redraw."""

from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.styles import DynamicStyle

from orch.shell.complete import OrchCompleter
from orch.shell.inputbox import InputBox
from shell_helpers import no_real_cli, rig  # noqa: F401


def box_and_rig(tmp_path):
    r = rig(tmp_path, env={})  # colour on
    assert r.shell.session.theme.color
    return InputBox(r.shell, InMemoryHistory(), OrchCompleter(r.shell)), r


def text_colour(style):
    return style.get_attrs_for_style_str("class:search-toolbar.text").color


def test_repeated_calls_give_the_same_style(tmp_path):
    box, _ = box_and_rig(tmp_path)
    assert box._style() is box._style()
    seen = DynamicStyle(box._style)
    assert seen.invalidation_hash() == seen.invalidation_hash()  # what prompt_toolkit compares before it repaints


def test_the_theme_command_still_changes_the_look(tmp_path):
    box, r = box_and_rig(tmp_path)
    before = box._style()
    r.run("/theme high-contrast")
    after = box._style()
    assert after is not before and after is box._style()
    assert text_colour(after) != text_colour(before)


def test_the_ascii_command_gives_a_new_style_too(tmp_path):
    box, r = box_and_rig(tmp_path)
    before = box._style()
    r.run("/ascii off" if r.shell.session.theme.ascii else "/ascii on")
    assert box._style() is not before and box._style() is box._style()
