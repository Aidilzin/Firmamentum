import dataclasses

import pytest

from orch.theme import BODY_CONTRAST, REFERENCE_BACKGROUNDS, THEME_NAMES, VARIANTS, Theme, contrast_ratio, resolve_theme
from shell_helpers import rig

TEXT_FIELDS = [f.name for f in dataclasses.fields(VARIANTS["dark"]["dark"]) if f.name != "line"]  # `line` is a drawn rule, not text


def test_the_ratio_function_matches_known_values():
    assert contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert contrast_ratio("#FFFFFF", "#000000") == pytest.approx(21.0)
    assert contrast_ratio("#777777", "#FFFFFF") == pytest.approx(4.48, abs=0.02)
    assert contrast_ratio("#123456", "#123456") == pytest.approx(1.0)


@pytest.mark.parametrize("name", ["mono", "high-contrast"])
@pytest.mark.parametrize("background", ["dark", "light"])
def test_every_colour_used_for_words_reaches_4_5_to_1_on_both_reference_backgrounds(name, background):
    palette = VARIANTS[name][background]
    for field in TEXT_FIELDS:
        for bg in REFERENCE_BACKGROUNDS[background]:
            ratio = contrast_ratio(getattr(palette, field), bg)
            assert ratio >= BODY_CONTRAST, f"{name}/{background}: {field} {getattr(palette, field)} on {bg} is {ratio:.2f}:1"
    for bg in REFERENCE_BACKGROUNDS[background]:
        assert contrast_ratio(palette.line, bg) >= 3.0  # a drawn line needs 3:1


@pytest.mark.parametrize("name", THEME_NAMES)
@pytest.mark.parametrize("background", ["dark", "light"])
def test_body_text_of_every_theme_reaches_4_5_to_1_on_the_background_it_is_made_for(name, background):
    if name == "dark" and background == "light" or name == "light" and background == "dark":
        pytest.skip("dark is for dark terminals and light for light ones; there is a warning for the other pairing")
    for bg in REFERENCE_BACKGROUNDS[background]:
        assert contrast_ratio(VARIANTS[name][background].text, bg) >= BODY_CONTRAST


def test_the_variant_follows_the_terminal_background_and_defaults_to_dark():
    assert Theme("mono").palette is VARIANTS["mono"]["dark"]
    assert Theme("mono", background="light").palette is VARIANTS["mono"]["light"]
    assert Theme("high-contrast", background="light").palette is VARIANTS["high-contrast"]["light"]
    assert Theme("high-contrast", background="nonsense").palette is VARIANTS["high-contrast"]["dark"]
    assert resolve_theme("mono", detected="light", env={}).palette is VARIANTS["mono"]["light"]
    assert resolve_theme("mono", env={}).palette is VARIANTS["mono"]["dark"]


def test_mono_has_no_hue():
    for variant in VARIANTS["mono"].values():
        for field in dataclasses.fields(variant):
            c = getattr(variant, field.name).lstrip("#")
            assert c[0:2] == c[2:4] == c[4:6], field.name


def test_slash_theme_accepts_the_new_names_and_remembers_them(tmp_path):
    r = rig(tmp_path)
    r.run("/theme mono")
    assert r.shell.session.theme.name == "mono"
    r.run("/theme high-contrast")
    assert r.shell.session.theme.name == "high-contrast"
    r.run("/theme neon")
    assert "unknown theme" in r.said and "mono" in r.said
