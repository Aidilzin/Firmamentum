"""Visual identity: palettes, glyphs, the demon registry and how a theme is chosen.

Pure data and small helpers, no rich import, so any front end (inline, plain, a future full-screen app) can use it.
A background colour is never set: the terminal keeps its own.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Mapping

THEME_NAMES = ("dark", "light")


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
PALETTES: dict[str, Palette] = {"dark": DARK, "light": LIGHT}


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


def all_glyphs() -> str:
    return (
        "".join(d.glyph for d in DEMONS.values())
        + "".join(u for u, _, _ in SYMBOLS.values())
        + "".join(BOXES["rounded"])
        + PROMPT_MARK[0]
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

    def __init__(self, name: str = "dark", color: bool = True, ascii_: bool = False, rounded: bool = True):
        if name not in PALETTES:
            raise ValueError(f"unknown theme {name!r}; valid: {', '.join(THEME_NAMES)}")
        self.name, self.color, self.ascii, self.rounded = name, color, ascii_, rounded
        self.palette = PALETTES[name]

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
    if name not in PALETTES:
        raise ValueError(f"unknown theme {name!r}; valid: {', '.join(THEME_NAMES)}")
    color = not env.get("NO_COLOR")  # https://no-color.org: any non-empty value
    return Theme(name, color=color, ascii_=cli_ascii or not can_encode(stream), rounded=console_has_rounded_corners(env, platform))
