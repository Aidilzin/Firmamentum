"""Visual identity: palettes, glyphs, the demon registry and how a theme is chosen.

Pure data and small helpers, no rich import, so any front end (inline, plain, a future full-screen app) can use it.
A background colour is never set: the terminal keeps its own.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import Mapping

THEME_NAMES = ("dark", "light", "mono", "high-contrast")
BACKGROUNDS = ("dark", "light")  # what a terminal can report; `mono` and `high-contrast` have a variant for each


@dataclass(frozen=True)
class Palette:
    laplace: str
    brillouin: str
    maxwell: str
    loschmidt: str
    descartes: str
    success: str
    warning: str
    error: str
    text: str
    dim: str
    line: str


DARK = Palette(
    laplace="#7AA2F7", brillouin="#7DCFFF", maxwell="#FF9E64", loschmidt="#BB9AF7", descartes="#F38BA8",
    success="#9ECE6A", warning="#E5C07B", error="#FF6B6B", text="#E6E9F5", dim="#8A90B0", line="#3B4266",
)  # fmt: skip
LIGHT = Palette(
    laplace="#2E5EAA", brillouin="#0E7C86", maxwell="#B85C00", loschmidt="#7A4FC2", descartes="#B4235A",
    success="#3F7D20", warning="#9A6B00", error="#C62828", text="#1F2340", dim="#5E6385", line="#C9CCE0",
)  # fmt: skip
# mono: no hue, so nothing depends on telling colours apart (the glyphs carry the meaning); body text is at least 7:1.
MONO_DARK = Palette(
    laplace="#F0F0F0", brillouin="#D0D0D0", maxwell="#E8E8E8", loschmidt="#C8C8C8", descartes="#DADADA",
    success="#FFFFFF", warning="#FFFFFF", error="#FFFFFF", text="#E0E0E0", dim="#A8A8A8", line="#808080",
)  # fmt: skip
MONO_LIGHT = Palette(
    laplace="#101010", brillouin="#303030", maxwell="#202020", loschmidt="#383838", descartes="#282828",
    success="#000000", warning="#000000", error="#000000", text="#202020", dim="#505050", line="#808080",
)  # fmt: skip
# high-contrast: saturated colours that keep at least 7:1 on pure black or white as well as on the usual terminal backgrounds.
HC_DARK = Palette(
    laplace="#9DBBFF", brillouin="#6FE9FF", maxwell="#FFB070", loschmidt="#D2B4FF", descartes="#FF9CBC",
    success="#7CFF7C", warning="#FFE55C", error="#FF8080", text="#FFFFFF", dim="#C8C8C8", line="#8A8A8A",
)  # fmt: skip
HC_LIGHT = Palette(
    laplace="#0A3C9C", brillouin="#00575F", maxwell="#8A3A00", loschmidt="#5A2A9A", descartes="#8A0F3F",
    success="#1A5C00", warning="#6B4A00", error="#9B0000", text="#000000", dim="#3A3A3A", line="#6A6A6A",
)  # fmt: skip
PALETTES: dict[str, Palette] = {"dark": DARK, "light": LIGHT}
VARIANTS: dict[str, dict[str, Palette]] = {
    "dark": {"dark": DARK, "light": DARK},
    "light": {"dark": LIGHT, "light": LIGHT},
    "mono": {"dark": MONO_DARK, "light": MONO_LIGHT},
    "high-contrast": {"dark": HC_DARK, "light": HC_LIGHT},
}  # the palette for a theme name and the terminal's background (dark when it is not known)

# the backgrounds a palette is checked against: pure black or white, and the usual dark and light terminal defaults
REFERENCE_BACKGROUNDS = {"dark": ("#000000", "#1A1B26"), "light": ("#FFFFFF", "#F5F5F5")}
BODY_CONTRAST = 4.5  # WCAG AA for normal text


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    rgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast_ratio(fg: str, bg: str) -> float:
    """The WCAG contrast ratio of two `#RRGGBB` colours, from 1 (same) to 21 (black on white)."""
    a, b = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


@dataclass(frozen=True)
class Demon:
    role: str  # internal role key; config keys stay unchanged
    name: str
    glyph: str
    ascii: str
    color: str  # attribute name on Palette


DEMONS: dict[str, Demon] = {
    "planner": Demon("planner", "Laplace", "✦", "*", "laplace"),
    "scout": Demon("scout", "Brillouin", "◎", "o", "brillouin"),
    "builder": Demon("builder", "Maxwell", "◆", "#", "maxwell"),
    "reviewer": Demon("reviewer", "Loschmidt", "↺", "<", "loschmidt"),
    "repair": Demon("repair", "Descartes", "✚", "+", "descartes"),
}

# symbol -> (unicode, ascii, palette attribute)
SYMBOLS: dict[str, tuple[str, str, str]] = {
    "ok": ("✓", "[ok]", "success"),
    "warn": ("!", "[!]", "warning"),
    "err": ("✗", "[x]", "error"),
    "star_done": ("✦", "*", "success"),
    "star_run": ("✧", "@", "text"),
    "star_pending": ("·", ".", "dim"),
    "line": ("─", "-", "line"),
}


# frame characters: top-left, top-right, bottom-left, bottom-right, horizontal, vertical
BOXES: dict[str, tuple[str, str, str, str, str, str]] = {
    "rounded": ("╭", "╮", "╰", "╯", "─", "│"),
    "square": ("┌", "┐", "└", "┘", "─", "│"),
    "ascii": ("+", "+", "+", "+", "-", "|"),
}
SPINNER_FRAMES = ("·", "✧", "✦", "✧")  # a slow twinkle
SPINNER_ASCII = (".", "+", "*", "+")
PROMPT_MARK = ("›", ">")  # unicode, ascii
ACTIVITY_ARROW = ("▸", ">")  # between a demon and the tool it used

DEMON_VERBS = {"planner": "charting", "scout": "surveying", "builder": "forging", "reviewer": "weighing", "repair": "mending"}
CREST_CHARS = 3  # the bright part that glides along the live verb
CREST_SPEED = 6  # characters a second, the pace of the spinner
CREST_BLEND = 0.35  # from the demon's colour towards white (towards black on a light background)

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # everything but \n and \t
_LINE_BREAKS = re.compile("[\n\t\u2028\u2029]")


def _mark(m: re.Match) -> str:
    c = ord(m.group())
    if c < 0x20:
        return "^" + chr(c + 64)
    return "^?" if c == 0x7F else f"\\x{c:02x}"


def safe(text: str) -> str:
    """`text` with control characters made visible. CRLF is a line end; a lone CR (it can overwrite a line) is shown as ^M."""
    return _CONTROL.sub(_mark, text.replace("\r\n", "\n"))


def one_line(text: str) -> str:
    """`safe(text)` kept to one line: a newline, a tab and the Unicode line separators become spaces."""
    return _LINE_BREAKS.sub(" ", safe(text))


def blend(color: str, toward: str, amount: float) -> str:
    """The `#RRGGBB` colour `amount` (0 to 1) of the way from `color` to `toward`."""
    a, b = (int(color[i : i + 2], 16) for i in (1, 3, 5)), (int(toward[i : i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(a, b))


def all_glyphs() -> str:
    return (
        "".join(d.glyph for d in DEMONS.values())
        + "".join(u for u, _, _ in SYMBOLS.values())
        + "".join(BOXES["rounded"])
        + PROMPT_MARK[0]
        + ACTIVITY_ARROW[0]
    )


def console_has_rounded_corners(env: Mapping[str, str], platform: str | None = None) -> bool:
    """False only in the classic Windows console host (PowerShell 5.1, cmd): its default font has no `╭╮╰╯`.
    Windows Terminal sets WT_SESSION and VS Code sets TERM_PROGRAM; the classic console sets neither."""
    platform = sys.platform if platform is None else platform
    return not (platform == "win32" and not env.get("WT_SESSION") and not env.get("TERM_PROGRAM"))


def can_encode(stream=None) -> bool:
    """True when the stream's encoding can write every glyph we use."""
    stream = stream if stream is not None else sys.stdout
    enc = getattr(stream, "encoding", None) or "ascii"
    try:
        all_glyphs().encode(enc)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


class Theme:
    """A resolved theme: palette plus the colour and ASCII switches."""

    def __init__(self, name: str = "dark", color: bool = True, ascii_: bool = False, rounded: bool = True, background: str | None = None):
        if name not in VARIANTS:
            raise ValueError(f"unknown theme {name!r}; valid: {', '.join(THEME_NAMES)}")
        self.name, self.color, self.ascii, self.rounded = name, color, ascii_, rounded
        self.background = background if background in BACKGROUNDS else "dark"  # only mono and high-contrast look at it
        self.palette = VARIANTS[name][self.background]

    def hex(self, attr: str) -> str:
        return getattr(self.palette, attr)

    def style(self, attr: str, bold: bool = False) -> str:
        """A rich style string for a palette attribute; empty (no colour) under NO_COLOR."""
        if not self.color:
            return "dim" if attr == "dim" else ("bold" if bold else "")
        return ("bold " if bold else "") + self.hex(attr)

    # demons
    def demon(self, role: str) -> Demon:
        return DEMONS[role]

    def demon_glyph(self, role: str) -> str:
        d = DEMONS[role]
        return d.ascii if self.ascii else d.glyph

    def demon_style(self, role: str, bold: bool = False) -> str:
        return self.style(DEMONS[role].color, bold)

    # frames, prompt mark, spinner
    def box_name(self) -> str:
        return "ascii" if self.ascii else ("rounded" if self.rounded else "square")

    def box(self) -> tuple[str, str, str, str, str, str]:
        return BOXES[self.box_name()]

    @property
    def dot(self) -> str:
        """The separator inside a line of text: a middle dot, or `|` in ASCII mode (U+00B7 is not ASCII, and `-` would read as a
        range in `5h 0 - 24h 0`)."""
        return "|" if self.ascii else "·"

    @property
    def title_dot(self) -> str:
        """The dot inside a title (the wordmark), where `-` reads fine: a middle dot, or `-` in ASCII mode."""
        return "-" if self.ascii else "·"

    def prompt_mark(self) -> str:
        return PROMPT_MARK[1] if self.ascii else PROMPT_MARK[0]

    def cont_mark(self) -> str:
        """The dim mark in front of the second and later lines of a multi-line input."""
        return "." if self.ascii else "…"

    def spinner(self, i: int) -> str:
        frames = SPINNER_ASCII if self.ascii else SPINNER_FRAMES
        return frames[i % len(frames)]

    # the live view
    @property
    def light(self) -> bool:
        """True when the palette is one that is drawn on a light background."""
        return self.palette in (LIGHT, MONO_LIGHT, HC_LIGHT)

    def verb(self, role: str) -> str:
        return DEMON_VERBS.get(role, "")

    def activity_arrow(self) -> str:
        return ACTIVITY_ARROW[1] if self.ascii else ACTIVITY_ARROW[0]

    def crest(self, attr: str) -> str:
        return blend(self.hex(attr), "#000000" if self.light else "#FFFFFF", CREST_BLEND)

    def shimmer(self, text: str, attr: str, now: float, still: bool = False) -> list[tuple[str, str, bool]]:
        """`text` as (piece, "#RRGGBB" or "", bold) runs, with a brighter, bold crest that glides along it. `still` (reduced
        motion) gives one plain run. Without colour the crest is only bold. The background is never set."""
        base = self.hex(attr) if self.color else ""
        if still or not text:
            return [(text, base, False)]
        head = int(now * CREST_SPEED) % (len(text) + CREST_CHARS)
        start, end = max(0, head - CREST_CHARS + 1), min(len(text), head + 1)
        crest = self.crest(attr) if self.color else ""
        runs = [(text[:start], base, False), (text[start:end], crest, True), (text[end:], base, False)]
        return [run for run in runs if run[0]]

    # symbols
    def sym(self, key: str) -> str:
        u, a, _ = SYMBOLS[key]
        return a if self.ascii else u

    def sym_style(self, key: str) -> str:
        return self.style(SYMBOLS[key][2])


def demon_name(role: str) -> str:
    d = DEMONS.get(role)
    return d.name if d else role


def demon_label(role: str, first: bool = False) -> str:
    """'Maxwell', or 'Maxwell (builder)' on first mention. Unknown roles come back unchanged."""
    d = DEMONS.get(role)
    if d is None:
        return role
    return f"{d.name} ({role})" if first else d.name


def resolve_theme(
    cli_theme: str | None = None,
    cli_ascii: bool = False,
    cfg_theme: str | None = None,
    env: Mapping[str, str] | None = None,
    stream=None,
    platform: str | None = None,
    detected: str | None = None,
) -> Theme:
    """--theme > ORCH_THEME > config ui.theme > the terminal's detected background > dark. NO_COLOR drops colour; ASCII with --ascii or an unfit encoding."""
    env = os.environ if env is None else env
    name = cli_theme or env.get("ORCH_THEME") or cfg_theme or detected or "dark"
    name = name.strip().lower()
    if name not in VARIANTS:
        raise ValueError(f"unknown theme {name!r}; valid: {', '.join(THEME_NAMES)}")
    color = not env.get("NO_COLOR")  # https://no-color.org: any non-empty value
    return Theme(name, color=color, ascii_=cli_ascii or not can_encode(stream), rounded=console_has_rounded_corners(env, platform), background=detected)
