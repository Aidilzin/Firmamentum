"""The bottom toolbar: a pure function from a small data record and the theme to prompt_toolkit fragments.

No background colour is ever set (theme rule): the toolbar style is `noreverse`."""

from __future__ import annotations

from dataclasses import dataclass, replace

from prompt_toolkit.styles import Style

from ..live import COMPACT_WIDTH, FULL_WIDTH, Activity, activity_runs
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


Fragments = list[tuple[str, str]]


def _groups(data: ToolbarData, theme: Theme) -> dict[str, Fragments]:
    """The numbers of the toolbar, one named group each, in display order."""
    dim, text = pt_style(theme, "dim"), pt_style(theme, "text")
    groups: dict[str, Fragments] = {"repo": [(dim, "repo "), (text, data.repo)]}
    if data.sandbox_off:
        groups["sandbox"] = [(pt_style(theme, "warning", True), "sandbox OFF")]
    run: Fragments = [(dim, "run ")]
    if data.run_id is None:
        run.append((text, "none"))
    else:
        run.append((text, short_run_id(data.run_id)))
        if data.run_status:
            run += [(text, " "), (pt_style(theme, _status_attr(data.run_status)), data.run_status)]
    groups["run"] = run
    groups["5h"] = [(dim, "5h "), (text, fmt_tokens(data.tokens_5h))]
    groups["cooldowns"] = [(dim, "cooldowns "), (pt_style(theme, "warning"), "; ".join(data.cooldowns)) if data.cooldowns else (text, "none")]
    return groups


def _join(groups: list[Fragments], theme: Theme) -> Fragments:
    sep = (pt_style(theme, "dim"), f" {theme.sym('star_pending')} ")
    out: Fragments = []
    for i, g in enumerate(groups):
        if i:
            out.append(sep)
        out += g
    return out


def toolbar_text(data: ToolbarData, theme: Theme) -> Fragments:
    return _join([*_groups(data, theme).values(), [(pt_style(theme, "dim"), "/help")]], theme)


# ---- the status row under the input box ----

DROP_ORDER = ("cooldowns", "5h", "hint", "run")  # what goes first when the row is too narrow; repo and sandbox always stay
FULL_DROP_ORDER = ("cooldowns", "run", "hint", "5h")  # a full row gives up the run id before the 5h figure


def _length(frags: Fragments) -> int:
    return sum(len(t) for _, t in frags)


def clip_row(frags: Fragments, width: int) -> Fragments:
    """The part of a row that fits in `width`."""
    out: Fragments = []
    for style, t in frags:
        if width <= 0:
            break
        out.append((style, t[:width]))
        width -= len(t)
    return out


def _activity_fragments(a: Activity, theme: Theme, now: float, reduced_motion: bool = False, width: int = FULL_WIDTH) -> Fragments:
    """The shared activity row (live.activity_runs) in prompt_toolkit styles."""
    return [(" ".join(x for x in (f"fg:{colour}" if colour else "", "bold" if bold else "") if x), text)
            for text, colour, bold in activity_runs(a, theme, now, reduced_motion, width)]  # fmt: skip


def _hint(theme: Theme) -> Fragments:
    dim = f" {theme.sym('star_pending')} "
    up = "up" if theme.ascii else "↑"
    return [(pt_style(theme, "dim"), f"/ commands{dim}{up} history{dim}Ctrl-D exit")]


def loop_row(theme: Theme, width: int, text: str, seconds: float, tail: str = "", warn: bool = False) -> Fragments:
    """The status row when the shell's loop does not answer: `running /doctor · 0:12`, or a warning that nothing works."""
    dim = pt_style(theme, "dim")
    clock = f"{int(seconds) // 60}:{int(seconds) % 60:02d}"
    head = (pt_style(theme, "warning", True), f"{theme.sym('warn')} {text}") if warn else (pt_style(theme, "text"), text)
    return clip_row([("", "  "), head, (dim, "".join(f" {theme.sym('star_pending')} {part}" for part in (clock, tail) if part))], width)


def status_row(data: ToolbarData, activity: Activity | None, theme: Theme, width: int, now: float, reduced_motion: bool = False) -> Fragments:
    """The one line under the input box: the activity slot (or a hint when idle) on the left, the numbers on the right.
    A pure function of its arguments; the spinner frame comes from `now`. Under pressure the right side loses cooldowns,
    then 5h, then the idle hint, then the run; a full row loses the run before 5h. The repo (and `sandbox OFF`) always stay."""
    groups = _groups(data, theme)
    if activity is not None and width < FULL_WIDTH:  # a narrow row keeps only the repo (and nothing at all when minimal)
        groups = {k: v for k, v in groups.items() if k == "repo"} if width >= COMPACT_WIDTH else {}
    left: Fragments = _activity_fragments(activity, theme, now, reduced_motion, width) if activity else _hint(theme)
    drop = list(FULL_DROP_ORDER if width >= FULL_WIDTH else DROP_ORDER)
    margin = 2  # the indent, and a gap between the halves

    def fits() -> bool:
        return margin + _length(left) + margin + _length(_join(list(groups.values()), theme)) <= width

    while not fits() and drop:
        what = drop.pop(0)
        if what == "hint":
            if activity is None:
                left = []
        else:
            groups.pop(what, None)
    if activity is not None and activity.latest and not fits():  # rather no tool call than a cut row
        left = _activity_fragments(replace(activity, latest=""), theme, now, reduced_motion, width)
    right = _join(list(groups.values()), theme)
    if left and margin + _length(left) + margin + _length(right) > width:
        left = clip_row(left, max(0, width - margin * 2 - _length(right)))  # a long phase is cut before the numbers are
    gap = max(margin, width - margin - _length(left) - _length(right))
    return clip_row([("", " " * margin), *left, ("", " " * gap), *right], width)
