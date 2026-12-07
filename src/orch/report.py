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
    return status_lines_from_meta(load_meta(run_dir), run_dir, repo_name, next_line)


def status_lines_from_meta(meta, run_dir: Path, repo_name: str | None = None, next_line: Callable[[NextAction], str] = str) -> list[str]:
    """The same table from a meta the caller already has (the shell shows a running run from the controller's last snapshot, so
    it never reads a meta.json that is being written)."""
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


Line = tuple[str, bool]  # (text, is_error): an error line goes to stderr in the one-shot commands and shows in the error colour in the shell


def merge_lines(r, run_name: str, sandboxed: bool) -> list[Line]:
    """What `orch merge` says for each outcome of `services.merge`. `r` is a MergeResult."""
    if r.outcome == "already":
        return [(f"{r.branch} is already part of {r.target}; recorded {r.sha[:8]}. No tests were run.", False)]
    if r.outcome == "cancelled":
        return [(f"Stopped by you. Nothing was merged; {r.target} is still at {r.target_sha[:8]}.", True)]
    if r.outcome == "cannot_run":
        what = "SANDBOX ERROR" if sandboxed else "Tests on the merge result: could not run"
        detail = r.tests_detail.rstrip()
        return [(f"{what}: {detail}{'' if detail.endswith(('.', '…')) else '.'} Nothing was merged.", True)]
    if r.outcome == "tests_failed":
        out: list[Line] = [(f"Tests on the merge result: FAIL ({r.tests_detail})", False),
                           (f"Nothing was merged; {r.target} is still at {r.target_sha[:8]}.", False)]  # fmt: skip
        if r.tests_file:
            out.append((f"Full test output: {r.tests_file}", False))
        out.append((f"To merge anyway: read `orch diff {run_name}` first, then `git merge --no-ff {r.branch}`. "
                    "That manual merge runs this repo's git hooks on this machine.", False))  # fmt: skip
        return out
    return [(f"Tests on the merge result: PASS ({r.tests_detail})", False), (f"Merged {r.branch} into {r.target} as {r.sha[:8]} (not pushed).", False)]


MERGE_EXIT = {"already": 0, "cancelled": 130, "cannot_run": 2, "tests_failed": 1}


def ask_lines(result) -> list[Line]:
    """The reply, a one-line footer, and the error kind when the call failed. `result` is an AgentResult."""
    lines: list[Line] = [(result.text, False),
                         (f"[{result.agent} | {result.model or 'default'} | {result.duration_ms / 1000:.1f}s | {result.total_tokens} tokens]", False)]  # fmt: skip
    if not result.ok:
        lines.append((f"Error: {result.error_kind.value}", True))
    return lines


def sandbox_test_lines(res) -> list[Line]:
    """The output of a by-hand sandbox test, the probe's blocked attempts, and the verdict. `res` is a ManualResult."""
    lines: list[Line] = []
    if res.run.stdout:
        lines.append((res.run.stdout.rstrip("\n"), False))
    if res.run.stderr.strip():
        lines.append((res.run.stderr.rstrip("\n"), True))
    lines += [(f"  blocked ({kind}): {how}", False) for kind, how in res.blocked]
    lines.append((res.message, res.verdict in ("error", "cancelled")))
    return lines
