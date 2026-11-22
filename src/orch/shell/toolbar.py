"""The bottom toolbar: a pure function from a small data record and the theme to prompt_toolkit fragments.

No background colour is ever set (theme rule): the toolbar style is `noreverse`."""

from __future__ import annotations

from dataclasses import dataclass

from prompt_toolkit.styles import Style

from ..theme import Theme
from ..view import fmt_tokens

TOOLBAR_STYLE = Style.from_dict({"bottom-toolbar": "noreverse", "bottom-toolbar.text": "noreverse"})
WARN_STATUSES = ("paused", "needs_input", "awaiting_approval", "cancelled")
ERR_STATUSES = ("failed", "rejected")


@dataclass(frozen=True)
class ToolbarData:
    repo: str
    run_id: str | None = None
    run_status: str | None = None  # as shown: `executing (stale)` for a dead run
    tokens_5h: int = 0
    cooldowns: tuple[str, ...] = ()
    sandbox_off: bool = False


def pt_style(theme: Theme, attr: str | None, bold: bool = False) -> str:
    """A prompt_toolkit style string for a palette attribute; no colour under NO_COLOR."""
    if not theme.color or attr is None:
        return "bold" if bold else ""
    return f"fg:{theme.hex(attr)}" + (" bold" if bold else "")


def short_run_id(run_id: str) -> str:
    """The timestamp part of a run id (`20261121T1556`), enough to tell today's runs apart."""
    return run_id.split("-", 1)[0][:13]


def _status_attr(status: str) -> str:
    base = status.split(" ", 1)[0]
    if "(stale)" in status or base in WARN_STATUSES:
        return "warning"
    if base in ERR_STATUSES:
        return "error"
    return "success" if base == "done" else "text"


def toolbar_text(data: ToolbarData, theme: Theme) -> list[tuple[str, str]]:
    dim, text = pt_style(theme, "dim"), pt_style(theme, "text")
    sep = (dim, f" {theme.sym('star_pending')} ")
    out: list[tuple[str, str]] = [(dim, "repo "), (text, data.repo)]
    if data.sandbox_off:
        out += [sep, (pt_style(theme, "warning", True), "sandbox OFF")]
    out += [sep, (dim, "run ")]
    if data.run_id is None:
        out.append((text, "none"))
    else:
        out.append((text, short_run_id(data.run_id)))
        if data.run_status:
            out += [(text, " "), (pt_style(theme, _status_attr(data.run_status)), data.run_status)]
    out += [sep, (dim, "5h "), (text, fmt_tokens(data.tokens_5h)), sep, (dim, "cooldowns ")]
    if data.cooldowns:
        out.append((pt_style(theme, "warning"), "; ".join(data.cooldowns)))
    else:
        out.append((text, "none"))
    out += [sep, (dim, "/help")]
    return out
