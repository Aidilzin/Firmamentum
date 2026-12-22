"""The bottom toolbar: a pure function from a small data record and the theme to prompt_toolkit fragments.

No background colour is ever set (theme rule): the toolbar style is `noreverse`."""

from __future__ import annotations

from dataclasses import dataclass, replace

from prompt_toolkit.styles import Style

from ..theme import DEMONS, Theme, demon_label, one_line
from ..view import fmt_tokens

TOOLBAR_STYLE = Style.from_dict({"bottom-toolbar": "noreverse", "bottom-toolbar.text": "noreverse"})
WARN_STATUSES = ("paused", "needs_input", "awaiting_approval", "cancelled")
ERR_STATUSES = ("failed", "rejected")


@dataclass(frozen=True)
class Activity:
    """What a run is doing right now: the slot at the left of the status row. The run controller sets it on
    `ShellSession.activity` (None when idle). `started` is on the same clock as the `now` given to `status_row`."""

    role: str  # a key of theme.DEMONS; "" when no demon is at work, and then `phase` is shown alone
    phase: str  # e.g. "building s2"
    started: float
    step: int = 0  # step n of m (0: not known yet)
    of: int = 0
    step_id: str | None = None  # s2
    state: str = "working"  # working | stopping | needs_you
    queued: int = 0  # typed lines waiting for the run to end
    presses: int = 0  # Ctrl-C presses while stopping
    note: str = ""  # needs_you: what to do, e.g. "approve s2 · /approve"
    verb: str = ""  # what the working demon is doing ("forging"): set, the row shimmers; empty, it shows `phase`
    latest: str = ""  # the newest tool call ("Bash orch-test"), shown on a full row


FULL_WIDTH, COMPACT_WIDTH = 99, 59  # the full row, the compact one, else the minimal one. prompt_toolkit on Windows reports one column less than the window has: a 100-column window is 99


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


def _clip(frags: Fragments, width: int) -> Fragments:
    out: Fragments = []
    for style, t in frags:
        if width <= 0:
            break
        out.append((style, t[:width]))
        width -= len(t)
    return out


def _elapsed(seconds: float) -> str:
    m, s = divmod(max(0, int(seconds)), 60)
    return f"{m}:{s:02d}" if m < 60 else f"{m // 60}:{m % 60:02d}:{s:02d}"


def _stop_hint(a: Activity, dot: str) -> str:
    return f"stopping{dot}Ctrl-C again: " + ("stop now" if a.presses < 2 else "leave")


LATEST_CHARS = 32  # the newest tool call on the status row; a longer one is cut


def _latest(a: Activity, theme: Theme) -> str:
    text = one_line(a.latest)
    if theme.ascii:
        text = text.replace("…", "...")
    mark = "..." if theme.ascii else "…"
    return text if len(text) <= LATEST_CHARS else text[: LATEST_CHARS - len(mark)] + mark


def _verb_fragments(a: Activity, theme: Theme, now: float, still: bool) -> Fragments:
    """`forging s2` in the demon's colour with the crest gliding over it."""
    text = f"{a.verb} {a.step_id}" if a.step_id else a.verb
    return [((f"fg:{colour}" if colour else "") + (" bold" if bold else ""), piece)
            for piece, colour, bold in theme.shimmer(text, DEMONS[a.role].color, now, still)]  # fmt: skip


def _activity_fragments(a: Activity, theme: Theme, now: float, reduced_motion: bool = False, width: int = FULL_WIDTH) -> Fragments:
    """Full (>= 100 columns): `✧ ◆ Maxwell building s2 · 2/3 · 1:23 · Esc stop`; compact (60 to 99): `✧ ◆ Maxwell s2 · 2/3 · 1:23`;
    minimal (< 60): `◆ 2/3 1:23`. The spinner frame and the glyph are in the working demon's colour. With no demon the row
    is `✧ testing s2 · 2/3 · 1:23 · Esc stop`, or `✧ ask claude · 0:05 · Esc stop`."""
    dim, text = pt_style(theme, "dim"), pt_style(theme, "text")
    who = DEMONS.get(a.role)
    demon = pt_style(theme, who.color, True) if who else text
    dot = f" {theme.sym('star_pending')} "
    mark = theme.sym("star_run") if reduced_motion else theme.spinner(int(now * 6))  # a steady marker, not an animation
    progress = f"{a.step}/{a.of}" if a.of else ""
    elapsed = _elapsed(now - a.started)
    queued = f"{a.queued} queued" if a.queued else ""
    if a.state == "needs_you":
        warn = pt_style(theme, "warning", True)
        if width < COMPACT_WIDTH:
            return [(warn, f"{theme.sym('warn')} {a.step_id or ''}".rstrip())]
        return [(warn, f"{theme.sym('warn')} needs you" + (f": {a.note}" if a.note and width >= FULL_WIDTH else f" {a.step_id or ''}".rstrip()))]
    if width < COMPACT_WIDTH:
        body = " ".join(x for x in (progress, elapsed) if x)
        head = mark
        if who:
            head = f"{mark} {theme.demon_glyph(a.role)}" if a.verb else theme.demon_glyph(a.role)
        return [(demon, head), (text, f" {'stopping' if a.state == 'stopping' else body}")]
    parts: Fragments = [(demon, f"{mark} {demon_label(a.role)}" if who else mark)]
    if not who:
        parts.append((text, f" {a.phase}"))
    elif a.verb:
        parts += [(text, " "), *_verb_fragments(a, theme, now, reduced_motion)]
        if width >= FULL_WIDTH and a.latest and a.state == "working":
            parts.append((dim, f"{dot}{_latest(a, theme)}"))
    elif width >= FULL_WIDTH:
        parts.append((text, f" {a.phase}"))
    elif a.step_id:
        parts.append((text, f" {a.step_id}"))
    for extra in (progress, elapsed):
        if extra:
            parts.append((dim, f"{dot}{extra}"))
    if width >= FULL_WIDTH:
        parts.append((pt_style(theme, "warning") if a.state == "stopping" else dim, f"{dot}{_stop_hint(a, dot).strip() if a.state == 'stopping' else 'Esc stop'}"))
    elif a.state == "stopping":
        parts.append((pt_style(theme, "warning"), f"{dot}stopping"))
    if queued:
        parts.append((dim, f"{dot}{queued}"))
    return parts


def _hint(theme: Theme) -> Fragments:
    dim = f" {theme.sym('star_pending')} "
    up = "up" if theme.ascii else "↑"
    return [(pt_style(theme, "dim"), f"/ commands{dim}{up} history{dim}Ctrl-D exit")]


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
        left = _clip(left, max(0, width - margin * 2 - _length(right)))  # a long phase is cut before the numbers are
    gap = max(margin, width - margin - _length(left) - _length(right))
    return _clip([("", " " * margin), *left, ("", " " * gap), *right], width)
