"""Text reports as lists of lines: pure functions over data, shared by the one-shot commands and the shell.

Nothing here prints or exits. The shell passes its own `next_line` to write the next steps as slash commands."""

from __future__ import annotations

import textwrap
from datetime import datetime
from pathlib import Path
from typing import Callable

from .budget import Cooldown, ModelSummary
from .runs import RunInfo, is_stale, load_meta, run_tokens
from .sandbox import OFF_WARNING
from .services import NextAction, next_actions
from .theme import demon_name
from .view import duration, fmt_elapsed, parse_utc


def local(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def status_lines(run_dir: Path, repo_name: str | None = None, next_line: Callable[[NextAction], str] = str) -> list[str]:
    """The step table of `orch status`: status, tokens, test result, commit, then what the human should do next."""
    meta = load_meta(run_dir)
    total_time = duration(meta.get("started_at"), meta.get("ended_at"))
    shown = f"{meta.get('status')} (stale)" if is_stale(run_dir, meta) else meta.get("status")
    lines = [f"Run: {run_dir.name}  status: {shown}" + (f"  time: {fmt_elapsed(total_time)}" if total_time is not None else "")]
    if meta.get("models"):
        routed = {r["role"]: r for r in meta.get("routing") or []}
        lines.append("Planning models: " + ", ".join(
            f"{demon_name(r)}={m}" + (" (fallback)" if routed.get(r, {}).get("fallback") else "") for r, m in meta["models"].items()
        ))
    ex = meta.get("exec")
    if ex:
        lines.append(f"Branch: {ex['branch']}  Worktree: {ex['worktree']}")
    if meta.get("sandbox") == "off":
        lines.append("WARNING: " + OFF_WARNING)
    elif meta.get("sandbox"):
        lines.append(f"Sandbox: {meta['sandbox']}")
    if meta.get("resume_after") and meta.get("status") == "paused":
        after = parse_utc(meta["resume_after"])
        if after:
            lines.append(f"Paused until {local(after)}")
    if meta.get("merged_sha"):
        lines.append(f"Merged into {meta.get('merged_into')} as {meta['merged_sha'][:8]}")
    lines.append(f"{'step':<6}{'status':<19}{'tokens':>9}  {'tests':<12}{'rounds':<8}{'review':<9}{'commit':<10}{'time':<8}title")
    for sid, s in (meta.get("steps") or {}).items():
        t = s.get("tests")
        tests = "-" if not t else ("pass" if t["passed"] else f"FAIL({t['exit_code']})")
        reviews = s.get("reviews") or []
        verdict = reviews[-1]["verdict"] if reviews else "-"
        rounds = str(s.get("rounds_total", 0))
        lines.append(
            f"{sid:<6}{s['status']:<19}{s.get('tokens', 0):>9}  {tests:<12}{rounds:<8}{verdict:<9}"
            f"{(s.get('commit') or '-')[:8]:<10}{fmt_elapsed(duration(s.get('started_at'), s.get('ended_at'))):<8}{s['title']}"
        )
        if s.get("roles_tokens"):
            lines.append("      tokens by role: " + ", ".join(f"{demon_name(r)}={n}" for r, n in s["roles_tokens"].items()))
        if s.get("roles_used"):
            lines.append("      models used: " + ", ".join(
                f"{demon_name(r)}={u['entry']}" + (" (fallback)" if u.get("fallback") else "") for r, u in s["roles_used"].items()
            ))  # fmt: skip
        for r in s.get("rounds") or []:
            lines.append(f"      round {r['n']}: {'+'.join(r['reasons'])}; {r['session']}; review={r.get('verdict') or '-'}"
                         + (f"; {r['outcome']}" if r.get("outcome") not in (None, "ok") else ""))  # fmt: skip
        for rv in reviews:
            minor = sum(1 for i in rv["issues"] if i["severity"] == "minor")
            lines.append(f"      review (round {rv['round']}): {rv['verdict']}; {len(rv['issues']) - minor} blocking, {minor} minor")
            for i in rv["issues"]:
                lines.append(textwrap.fill(f"[{i['severity']}] {i['file']}:{i.get('line') or '-'} {i['problem']}", width=100,
                                           initial_indent=" " * 8, subsequent_indent=" " * 12))
        for w in s.get("warnings") or []:
            lines.append(f"      warning: {w}")
        if s.get("question"):
            lines.append(f"      question: {s['question']}")
        if s.get("rule"):
            lines.append(f"      needs approval: {s['rule']} {s.get('flagged') or s.get('summary') or ''}")
        if s.get("error"):
            lines.append(f"      error: {s['error']}")
    if not meta.get("steps"):
        lines.append("(not started)")
    by_role, total = run_tokens(meta)
    roles = ", ".join(f"{demon_name(r)}={n:,}" for r, n in by_role.items())
    lines.append(f"Run tokens: {total:,} total" + (f" ({roles})" if roles else ""))
    nxt = next_actions(meta, run_dir, repo_name)
    if nxt:
        lines.append("Needs from you:")
        lines += [f"  {next_line(a)}" for a in nxt]
    return lines


def runs_lines(items: list[RunInfo]) -> list[str]:
    if not items:
        return ["(no runs)"]
    return [f"{r.run_id:<60} {r.shown_status:<12} {r.created[:19].replace('T', ' ')}" for r in items]


def usage_lines(label: str, by_model: list[ModelSummary], cancelled: int) -> list[str]:
    lines = [f"Usage, last {label}", f"{'agent':<8}{'model':<22}{'calls':>8}{'tokens':>12}{'failures':>10}"]
    if not by_model:
        lines.append("(no calls logged)")
    lines += [f"{r.agent:<8}{r.model:<22}{r.calls:>8}{r.tokens:>12}{r.failures:>10}" for r in by_model]
    if cancelled:
        lines.append(f"{cancelled} call(s) cancelled, tokens unknown (counted as 0)")
    return lines


def cooldown_lines(items: list[Cooldown]) -> list[str]:
    if not items:
        return ["(no active cooldowns)"]
    return [f"{c.agent}:{c.model if c.model != '*' else '*':<10} until {local(c.until)}  {c.reason[:80]!r}" for c in items]
