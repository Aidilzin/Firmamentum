"""The quick commands: read what is stored and print it. None of them calls an agent or costs quota.

Each is a thin printer over `services` and `report`, the same ones the one-shot commands use."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .. import doctor as doctor_mod
from .. import report, services
from ..plan import format_plan
from ..runs import load_meta
from ..ui import render_doctor, render_rich
from ..view import build_run_view
from .console import ShellConsole
from .draw import Drawn, Words
from .parse import Command
from .state import ShellSession
from .types import Confirm

AGENTS = ("claude", "agy")

_SLASH = {
    "answer_plan": '/answer "<your answer>"',
    "answer_step": '/answer {step} "<your answer>"',
    "approve": "/approve {step}",
    "approve_retry": "/approve {step} --retry",
    "reject": "/reject {step}",
    "resume": "/resume {run}",
    "diff_step": "/diff {run} --step {step}",
    "diff_run": "/diff {run}",
    "merge": "/merge {run}",
    "exec": "/exec {run}",
    "plan_again": "/plan {text}",
}
_NEEDS_CURRENT = ("answer_plan", "answer_step", "approve", "approve_retry", "reject")  # these take no run: they act on the current one


def slash_command(a: services.NextAction, current_run: str | None, session_repo: str | None, use_first: bool = True) -> str:
    """One next action as a shell command. The run id is left out when it is the current run, and so is --repo when it is the
    session's; a command that cannot name a run gets `/use <run>` before it when the run is not the current one."""
    here = a.run_id == current_run
    words = _SLASH[a.kind].format(run="" if here else a.run_id, step=a.step, text=services._quoted(a.text or ""))
    text = " ".join(words.split())
    if a.repo and a.repo != session_repo and a.kind not in _NEEDS_CURRENT:
        text += f" --repo {a.repo}"
    if use_first and a.kind in _NEEDS_CURRENT and not here:
        text = f"/use {a.run_id}, then {text}"
    return text


def slash_line(a: services.NextAction, current_run: str | None, session_repo: str | None) -> str:
    """The line `Needs from you:` shows in the shell: the same text as `str(a)`, with slash commands."""
    if a.kind == "step_failed":
        return str(a)
    cmd = slash_command(a, current_run, session_repo)
    if a.kind in ("approve", "approve_retry"):
        return f"{cmd}   # {a.reason}  (or: {slash_command(a.alt, current_run, session_repo, False)})"
    if a.kind == "diff_run":
        return f"{cmd}   # {a.reason}, then: {slash_command(a.alt, current_run, session_repo, False)}"
    if a.reason is None and a.kind not in services._ALWAYS_COMMENTED:
        return cmd
    return f"{cmd}   # {a.reason}"


def _repo_arg(cmd: Command) -> str | None:
    v = cmd.values("--repo")
    return v[0] if v else None


def _run_dir(shell: ShellSession, cmd: Command):
    return shell.find_run_dir(cmd.args[0] if cmd.args else None, _repo_arg(cmd))


def status(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    target = shell.session.repo(_repo_arg(cmd))
    run_dir = _run_dir(shell, cmd)
    c = shell.controller
    running_here = c is not None and c.active and run_dir.name == shell.run_id
    if running_here and c.latest is None:  # planning: there is no state of the run to show yet
        console.line(f"Run: {run_dir.name}  status: {c.job.label} in progress (nothing is stored yet)")
        return True
    meta = c.latest if running_here else load_meta(run_dir)  # a running run is read from the last event, never from disk
    view = build_run_view(meta)
    if view.steps or view.demons:  # a run that has not started has nothing to draw
        console.print(Drawn(lambda theme, width: render_rich(view, theme, with_footer=False)), "")
    session_repo = shell.session.repo().name
    console.lines(report.status_lines_from_meta(meta, run_dir, target.name, next_line=lambda a: slash_line(a, shell.run_id, session_repo)))
    return True


def runs(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    console.lines(report.runs_lines(services.run_list(shell.session.repo(_repo_arg(cmd)))))
    return True


def show(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    target = shell.session.repo(_repo_arg(cmd))
    run_dir = _run_dir(shell, cmd)
    _, stored = services.stored_plan(target, run_dir.name)
    console.line(f"Run: {run_dir.name}")
    with console.private("(plan not stored)"):
        console.line(format_plan(stored) if stored is not None else "(no plan stored: the run failed or is incomplete)")
    return True


def diff(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    target = shell.session.repo(_repo_arg(cmd))
    step = cmd.values("--step")
    with console.private("(diff not stored)"):
        for part in services.diff_run(target, _run_dir(shell, cmd), step[0] if step else None):
            console.line((part.header or "") + part.text)
    return True


def clean(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    target = shell.session.repo(_repo_arg(cmd))
    r = services.clean_run(target, _run_dir(shell, cmd))
    if not r.executed:
        console.line("The run was never executed." if r.streams else "Nothing to clean: the run was never executed.")
    elif r.removed:
        console.line(f"Removed worktree {r.worktree}; branch {r.branch} kept.")
    else:
        console.line("No worktree to remove.")
    if r.streams:
        console.line(r.streams_line)
    return True


def usage(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    window, days = cmd.values("--window"), cmd.values("--days")
    if window and days:
        console.error("give --window or --days, not both")
        return True
    if window:
        try:
            delta, label = services.parse_window(window[0]), window[0]
        except ValueError as e:
            console.error(str(e))
            return True
    else:
        try:
            n = int(days[0]) if days else 7
            if n < 1:
                raise ValueError
        except ValueError:
            console.error(f"bad --days {days[0]!r}; use a whole number of days, e.g. 7")
            return True
        delta, label = timedelta(days=n), f"{n} day(s)"
    rep = services.usage_report(datetime.now(timezone.utc) - delta, shell.session.db_path)
    console.lines(report.usage_lines(label, rep.models, rep.cancelled))
    return True


def cooldowns(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    agent = cmd.args[0] if cmd.args else None
    if agent is not None and agent not in AGENTS:
        console.error(f"unknown agent {agent!r}; use claude or agy")
        return True
    if cmd.flag("--clear"):
        n = services.cooldown_clear(agent, shell.session.db_path)
        console.line(f"Cleared {n} cooldown(s)" + (f" for {agent}." if agent else "."))
    elif agent:
        console.error("an agent only goes with --clear")
    else:
        console.lines(report.cooldown_lines(services.cooldown_list(shell.session.db_path)))
    return True


def doctor(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    from .. import cli  # the adapter registry lives there; tests replace cli.get_adapter

    dctx = doctor_mod.Context()
    if dctx.db_path is None:
        dctx.db_path = shell.session.db_path
    checks = doctor_mod.run_checks(dctx)
    if cmd.flag("--live"):
        if confirm("--live makes one tiny call to claude (sonnet) and one to agy; each costs ~13k-20k tokens of plan quota. Make the calls?"):
            checks += doctor_mod.live_checks(lambda name: cli.get_adapter(cli.AgentName(name)))
        else:
            console.line("Skipped the live calls.")
    bad = sum(c.level == doctor_mod.ERR for c in checks)
    warn = sum(c.level == doctor_mod.WARN for c in checks)
    summary = Words(f"{len(checks)} checks: {bad} failed, {warn} to look at.", "error" if bad else ("warning" if warn else "success"))
    console.print(Drawn(lambda theme, width: render_doctor(checks, theme)), "", summary)
    return True


def version(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    console.lines([f"orch {ver}" if name == "orch" else f"{name}: {ver}" for name, ver in services.version_info()])
    return True


def sandbox(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    what = cmd.args[0].lower()
    if what == "test":
        from .runcmds import sandbox_test_cmd  # a job on the run controller: it runs for minutes

        return sandbox_test_cmd(shell, cmd, console, confirm)
    if what != "check":
        console.error(f"say /sandbox check or /sandbox test, not {cmd.args[0]!r}")
        return True
    result = services.sandbox_check(shell.session.repo(_repo_arg(cmd)), shell.session.config)
    for text, is_error in result.lines:
        console.line(text, "error" if is_error else None)
    return True


QUICK_COMMANDS = {
    "status": status, "runs": runs, "show": show, "diff": diff, "clean": clean, "usage": usage, "cooldowns": cooldowns,
    "doctor": doctor, "version": version, "sandbox": sandbox,
}  # fmt: skip
