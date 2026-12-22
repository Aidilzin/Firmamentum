"""The verbs, the gliding crest and the shared control-character cleaner of the live view."""

import pytest

from orch.shell import console
from orch.theme import (
    BACKGROUNDS, CREST_CHARS, DEMON_VERBS, DEMONS, REFERENCE_BACKGROUNDS, THEME_NAMES, Theme, contrast_ratio, one_line, safe,
)  # fmt: skip

TEXT = "forging s2"
THEMES = [(name, background) for name in THEME_NAMES for background in BACKGROUNDS]


def crest_of(runs):
    return "".join(piece for piece, _, bold in runs if bold)


def test_every_demon_has_a_verb_and_the_arrow_has_an_ascii_form():
    assert set(DEMON_VERBS) == set(DEMONS)
    assert [Theme().verb(r) for r in ("planner", "scout", "builder", "reviewer", "repair", "ask")] == [
        "charting", "surveying", "forging", "weighing", "mending", "",
    ]  # fmt: skip
    assert Theme().activity_arrow() == "▸" and Theme(ascii_=True).activity_arrow() == ">"


def test_the_crest_glides_over_the_whole_text_and_keeps_it_intact():
    theme, lit = Theme(), set()
    for tick in range(len(TEXT) + CREST_CHARS):
        runs = theme.shimmer(TEXT, "maxwell", tick / 6)
        assert "".join(piece for piece, _, _ in runs) == TEXT
        assert len(crest_of(runs)) <= CREST_CHARS
        offset = 0
        for piece, colour, bold in runs:
            assert colour == (theme.crest("maxwell") if bold else theme.hex("maxwell"))
            if bold:
                lit.update(range(offset, offset + len(piece)))
            offset += len(piece)
    assert lit == set(range(len(TEXT)))


def test_reduced_motion_holds_the_text_still_and_plain():
    theme = Theme()
    for now in (0.0, 0.5, 1.2):
        assert theme.shimmer(TEXT, "maxwell", now, still=True) == [(TEXT, theme.hex("maxwell"), False)]


def test_without_colour_the_crest_is_only_bold():
    runs = Theme(color=False).shimmer(TEXT, "maxwell", 0.5)
    assert all(colour == "" for _, colour, _ in runs) and crest_of(runs)
    assert Theme(color=False).shimmer(TEXT, "maxwell", 0.5, still=True) == [(TEXT, "", False)]


@pytest.mark.parametrize("name,background", THEMES)
def test_the_crest_never_has_less_contrast_than_the_colour_it_lights(name, background):
    theme = Theme(name, background=background)
    on = REFERENCE_BACKGROUNDS["light" if theme.light else "dark"]
    for demon in DEMONS.values():
        base, crest = theme.hex(demon.color), theme.crest(demon.color)
        for bg in on:
            assert contrast_ratio(crest, bg) >= contrast_ratio(base, bg)
            if name == "high-contrast":
                assert contrast_ratio(crest, bg) >= 7
            elif name == "mono":
                assert contrast_ratio(crest, bg) >= 4.5
        if name == "mono":
            assert crest[1:3] == crest[3:5] == crest[5:7]  # no hue


def test_control_characters_are_made_visible_and_one_line_stays_one_line():
    hostile = "a\x1b]0;pwned\x07b\x1b[2Jc\rd\x9be\nf\tg\u2028h"
    assert "\x1b" not in safe(hostile) and "\x07" not in safe(hostile) and "\x9b" not in safe(hostile)
    assert "\n" in safe(hostile)  # safe() keeps the text's own lines
    assert one_line(hostile) == "a^[]0;pwned^Gb^[[2Jc^Md\\x9be f g h"
    assert console.safe is safe
