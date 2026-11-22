"""orch command line: ask, usage, version, plan, runs, show, exec, run, resume, approve, reject, answer, merge, status, diff, clean."""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import sys
import textwrap
import threading
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.text import Text

from .adapters import AgentAdapter, AgentRequest, AntigravityAdapter, ClaudeCodeAdapter
from . import budget
from .budget import run_agent, summary, summary_by_model
from .config import ConfigError
from . import services, versions
from .session import Session
from .theme import demon_label, demon_name, resolve_theme
from .ui import make_view, render_doctor, render_plain, render_rich
from . import doctor as doctor_mod
from . import home as home_mod
from . import sandbox as sandbox_mod
from . import sandbox_manual as manual_mod
from .sandbox import OFF_WARNING
from .view import build_run_view, duration, fmt_elapsed
from .plan import format_plan
from .services import EXIT_CODES, next_actions
from .runs import RunNotFound, find_run, is_stale, list_runs, load_meta, load_plan, run_tokens

app = typer.Typer(help="Orchestrate Claude Code and Antigravity CLIs.")



class AgentName(str, Enum):
    claude = "claude"
    agy = "agy"


def get_adapter(name: AgentName) -> AgentAdapter:
    """Adapter registry. Tests monkeypatch this to inject a FakeAdapter."""
    return {AgentName.claude: ClaudeCodeAdapter, AgentName.agy: AntigravityAdapter}[name]()


def _is_terminal() -> bool:
    """The shell needs a console on both sides: piped input or output gets the one-shot behaviour."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _wants_shell() -> bool:
    return not os.environ.get("ORCH_NO_SHELL") and _is_terminal()


@app.callback(invoke_without_command=True)
def _main(
    ctx: typer.Context,
    theme: Optional[str] = typer.Option(None, "--theme", help="Colour theme: dark or light (default: config ui.theme, ORCH_THEME, else dark)."),
    ascii_: bool = typer.Option(False, "--ascii", help="ASCII glyphs only (automatic when the terminal cannot show the star glyphs)."),
) -> None:
    """Choose the theme; with no subcommand, show the home screen."""
    session = Session(theme=theme, ascii_=ascii_)  # a config that cannot be loaded is kept as session.config_error
    ctx.obj = session
    try:
        session.theme  # an unknown theme name is refused here, before the subcommand runs
    except ValueError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2)
    if ctx.invoked_subcommand is None:
        if _wants_shell():
            from .shell import run_shell

            raise typer.Exit(run_shell(session))
        console = Console()
        data = home_mod.build_home(session.config_or_none, session.db_path, config_error=session.config_error)
        for line in home_mod.render_home(data, session.theme):
            console.print(line)


@app.command("shell")
def shell_cmd(ctx: typer.Context) -> None:
    """Open the interactive shell (needs a terminal; ignores ORCH_NO_SHELL)."""
    if not _is_terminal():
        typer.echo("Error: orch shell needs a terminal (stdin and stdout must not be redirected).", err=True)
        raise typer.Exit(2)
    from .shell import run_shell

    raise typer.Exit(run_shell(ctx.obj))


@app.command()
def ask(
    ctx: typer.Context,
    agent: AgentName = typer.Option(..., "--agent", help="Which CLI to use."),
    prompt: Optional[str] = typer.Option(None, "--prompt", help="Prompt text."),
    file: Optional[Path] = typer.Option(None, "--file", help="Read the prompt from a file."),
    model: Optional[str] = typer.Option(None, "--model", help="Passed to the CLI's --model."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Working directory for the CLI."),
    json_out: bool = typer.Option(False, "--json", help="Print the AgentResult as JSON."),
) -> None:
    if (prompt is None) == (file is None):
        typer.echo("Error: give exactly one of --prompt or --file.", err=True)
        raise typer.Exit(2)
    text = prompt if prompt is not None else file.read_text(encoding="utf-8")  # type: ignore[union-attr]
    request = AgentRequest(prompt=text, cwd=cwd.resolve(), model=model)
    result = run_agent(get_adapter(agent), request, ctx.obj.db_path)
    if json_out:
        typer.echo(result.model_dump_json(indent=2))
    else:
        typer.echo(result.text)
        typer.echo(
            f"[{result.agent} | {result.model or 'default'} | {result.duration_ms / 1000:.1f}s"
            f" | {result.total_tokens} tokens]"
        )
    if not result.ok:
        typer.echo(f"Error: {result.error_kind.value}", err=True)
        raise typer.Exit(1)


@app.command()
def version() -> None:
    """Print orch, claude and agy versions."""
    typer.echo(f"orch {versions.orch_version()}")
    for name in ("claude", "agy"):
        typer.echo(f"{name}: {versions.cli_version(name)}")


@app.command()
def usage(
    ctx: typer.Context,
    days: int = typer.Option(7, "--days", help="Look back this many days."),
    window: Optional[str] = typer.Option(None, "--window", help="Look back this long instead, e.g. 5h, 24h, 7d, 30m."),
    json_out: bool = typer.Option(False, "--json", help="Print the summary as JSON."),
) -> None:
    """Print call, token and failure totals per agent and model (--json for JSON output)."""
    now = datetime.now(timezone.utc)
    if window is not None:
        try:
            delta = parse_window(window)
        except ValueError as e:
            typer.echo(f"Error: {e}", err=True)
            raise typer.Exit(2)
        label = window
    else:
        delta, label = timedelta(days=days), f"{days} day(s)"
    since = now - delta
    db = ctx.obj.db_path
    rows = summary(since, db)
    by_model = summary_by_model(since, db)
    cancelled = budget.unknown_token_calls(since, db)
    if json_out:
        payload = {
            "days": days,
            "window": window,
            "since": since.isoformat(timespec="seconds"),
            "agents": [asdict(r) for r in rows],
            "models": [asdict(r) for r in by_model],
            "cancelled_calls": cancelled,
        }
        typer.echo(json.dumps(payload, indent=2))
        return
    typer.echo(f"Usage, last {label}")
    typer.echo(f"{'agent':<8}{'model':<22}{'calls':>8}{'tokens':>12}{'failures':>10}")
    if not by_model:
        typer.echo("(no calls logged)")
    for r in by_model:
        typer.echo(f"{r.agent:<8}{r.model:<22}{r.calls:>8}{r.tokens:>12}{r.failures:>10}")
    if cancelled:
        typer.echo(f"{cancelled} call(s) cancelled, tokens unknown (counted as 0)")


def parse_window(text: str) -> timedelta:
    m = re.fullmatch(r"\s*(\d+)\s*([mhd])\s*", text.lower())
    if not m or int(m.group(1)) == 0:
        raise ValueError(f"bad --window {text!r}; use a number and m, h or d, e.g. 5h, 24h, 7d")
    n, unit = int(m.group(1)), m.group(2)
    key = {"m": "minutes", "h": "hours", "d": "days"}[unit]
    return timedelta(**{key: n})


def _parse_utc(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _local(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M %Z")


@app.command()
def cooldowns(
    ctx: typer.Context,
    agent: Optional[AgentName] = typer.Argument(None, help="With --clear: only this agent."),
    clear: bool = typer.Option(False, "--clear", help="Remove cooldowns (all, or only AGENT's)."),
) -> None:
    """List active cooldowns; --clear [agent] removes them (when you know the limit has reset)."""
    if clear:
        n = budget.clear_cooldowns(agent.value if agent else None, ctx.obj.db_path)
        typer.echo(f"Cleared {n} cooldown(s)" + (f" for {agent.value}." if agent else "."))
        return
    items = budget.active_cooldowns(db_path=ctx.obj.db_path)
    if not items:
        typer.echo("(no active cooldowns)")
    for c in items:
        typer.echo(f"{c.agent}:{c.model if c.model != '*' else '*':<10} until {_local(c.until)}  {c.reason[:80]!r}")


def _print_plan(r: services.PlanResult, *, summary: bool, details: bool = False) -> None:
    """Print a planning result. Returns only for a usable plan; exits when planning stopped or needs an answer."""
    typer.echo(f"Run: {r.run_dir.name}")
    outcome = r.outcome
    if outcome.plan is None:
        if details:
            typer.echo(f"Details: {r.run_dir / 'planner_raw.json'}  [{outcome.total_tokens} tokens]", err=True)
        typer.echo(f"Error: {outcome.error}", err=True)
        for n in r.next:
            typer.echo(f"Next: {n}")
        raise typer.Exit(r.exit_code)
    typer.echo(format_plan(outcome.plan))
    if summary:
        typer.echo(f"\n[{r.meta['status']} | {outcome.total_tokens} tokens | {len(outcome.results)} call(s)]")
    if outcome.plan.needs_input:
        for n in r.next:
            typer.echo(f"Next: {n}")
        raise typer.Exit(r.exit_code)


def _repo_or_exit(session: Session, repo_arg):
    try:  # a config that cannot be loaded is reported here too (session.repo reads session.config)
        return session.repo(repo_arg)
    except ConfigError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2)


@app.command()
def plan(
    ctx: typer.Context,
    request: str = typer.Argument(..., help="What you want done."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    scout: bool = typer.Option(False, "--scout", help="Run the scout role first (costs extra quota)."),
    model: Optional[list[str]] = typer.Option(None, "--model", help="role=model, repeatable."),
) -> None:
    """Ask the Planner for a plan and store it under .orch/runs/."""
    session = ctx.obj
    cfg = _load_cfg(session, model)
    target = _repo_or_exit(session, repo)
    r = _planning(services.plan_run, request, target, cfg, lambda name: get_adapter(AgentName(name)), scout=scout,
                  db_path=session.db_path)  # fmt: skip
    _print_plan(r, summary=True, details=True)
    for n in r.next:
        typer.echo(f"Next: {n}")


@app.command()
def runs(ctx: typer.Context, repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path.")) -> None:
    """List stored runs, newest first."""
    target = _repo_or_exit(ctx.obj, repo)
    items = list_runs(target.path)
    if not items:
        typer.echo("(no runs)")
    for r in items:
        typer.echo(f"{r.run_id:<60} {r.shown_status:<12} {r.created[:19].replace('T', ' ')}")


@app.command()
def show(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path."),
) -> None:
    """Print a stored plan."""
    target = _repo_or_exit(ctx.obj, repo)
    try:
        d = find_run(target.path, run_id)
    except RunNotFound as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1)
    stored = load_plan(d)
    typer.echo(f"Run: {d.name}")
    if stored is None:
        typer.echo("(no plan stored: the run failed or is incomplete)")
        raise typer.Exit(1)
    typer.echo(format_plan(stored))


def _find_or_exit(target, run_id: str) -> Path:
    try:
        return find_run(target.path, run_id)
    except RunNotFound as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1)


def _or_exit(fn, *args, **kw):
    """Call a service; print an expected refusal and exit with its code."""
    try:
        return fn(*args, **kw)
    except services.ServiceError as e:
        typer.echo(f"Error: {e.message}", err=True)
        raise typer.Exit(e.code)


def _load_cfg(session: Session, model: list[str] | None):
    try:
        session.set_overrides(model or [])
        return session.config
    except ConfigError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2)


def next_commands(run_dir: Path, repo_name: str | None = None) -> list[str]:
    """The exact command(s) the human should run next, one line per stopped step."""
    return [str(a) for a in next_actions(load_meta(run_dir), run_dir, repo_name)]


def _status_table(run_dir: Path, repo_name: str | None = None) -> str:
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
        after = _parse_utc(meta["resume_after"])
        if after:
            lines.append(f"Paused until {_local(after)}")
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
    nxt = next_commands(run_dir, repo_name)
    if nxt:
        lines.append("Needs from you:")
        lines += [f"  {n}" for n in nxt]
    return "\n".join(lines)


def _emit_status(run_dir: Path, repo_name: str | None = None, header: bool = True, theme=None) -> None:
    """Constellation + demon lines (coloured on a terminal, plain otherwise), then the detailed step table."""
    view = build_run_view(load_meta(run_dir)) if header else None
    if view is not None and (view.steps or view.demons):  # a run that has not started has nothing to draw
        theme = theme or resolve_theme()
        if sys.stdout.isatty():
            Console().print(render_rich(view, theme, with_footer=False))
        else:
            for line in render_plain(view, theme):
                typer.echo(line)
        typer.echo("")
    typer.echo(_status_table(run_dir, repo_name))


PLAIN_OPT = typer.Option(False, "--plain", help="Line-by-line output, no live table (automatic when not a terminal).")
HIDDEN_OPT = typer.Option(
    None, "--hidden-tests",
    help="PRACTICE USE ONLY. Directory of test files copied into the worktree's tests/ after the builder "
         "finishes a step and before the checks, so the builder never sees them (forces a real repair round). "
         "Must be outside the repo and any worktree; refused if a file name already exists in tests/.",
)  # fmt: skip


def _result_text(outcome) -> str:
    """`done` alone when the whole run finished; otherwise status, the step (if any) and the message."""
    if outcome.status == "done" and not outcome.step_id:
        return "done"
    return outcome.status + (f" ({outcome.step_id})" if outcome.step_id else "") + (f": {outcome.message}" if outcome.message else "")


def _install_sigint(ex):
    """Ctrl-C during a run: 1st press cancels (the agent is killed, the step saved), 2nd stops now (waits only for a
    commit or a save in progress), 3rd exits at once. The default handler is NOT put back while stopping.
    Returns the previous handler, or None when not on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return None
    presses = 0

    def handler(signum, frame) -> None:
        nonlocal presses
        presses += 1
        if presses == 1:
            sys.stderr.write("\nstopping the run (Ctrl-C again: stop now)\n")
            ex.cancel()
        elif presses == 2:
            ex.stop_now()
        else:
            raise SystemExit(130)

    return signal.signal(signal.SIGINT, handler)


def _restore_sigint(previous) -> None:
    if previous is not None:
        signal.signal(signal.SIGINT, previous)


class _PlanStop:
    """What Ctrl-C drives while the planner runs: the same two calls as an Executor, on a cancel token."""

    def __init__(self) -> None:
        self.event = threading.Event()

    def cancel(self) -> None:
        self.event.set()

    def stop_now(self) -> None:
        self.event.set()
        raise KeyboardInterrupt


def _planning(fn, *args, **kw) -> services.PlanResult:
    """Run a planning service with Ctrl-C wired to its cancel token (1st press cancels, 2nd stops now, 3rd exits)."""
    stop = _PlanStop()
    previous = _install_sigint(stop)
    try:
        return fn(*args, cancel=stop.event, **kw)
    except KeyboardInterrupt:  # the second press landed outside the planner call
        typer.echo("Error: planning cancelled by you", err=True)
        raise typer.Exit(130)
    finally:
        _restore_sigint(previous)


def _drive(target, run_dir: Path, cfg, action: str = "start", plain: bool = False, hidden_tests: Path | None = None,
           theme=None, db_path: Path | None = None, **kw) -> None:  # fmt: skip
    theme = theme or resolve_theme()
    view = make_view(plain, typer.echo, {r: es[0].label for r, es in cfg.roles.items()}, theme)
    ex = services.build_executor(target, run_dir, cfg, lambda name: get_adapter(AgentName(name)), log=view.log,
                                 on_event=view.on_event if view.live else None, hidden_tests=hidden_tests, db_path=db_path)  # fmt: skip
    previous = _install_sigint(ex)
    try:
        with view:
            outcome = services.drive(ex, action, **kw)
    except services.ServiceError as e:
        typer.echo(f"Error: {e.message}", err=True)
        raise typer.Exit(e.code)
    finally:
        _restore_sigint(previous)
    typer.echo("")
    _emit_status(run_dir, target.name, header=not view.live, theme=theme)
    typer.echo(f"\nResult: {_result_text(outcome)}")
    nxt = next_commands(run_dir, target.name)
    for n in nxt:
        typer.echo(f"Next: {n}")
    view.show_stop(outcome.status, outcome.step_id, outcome.message, load_meta(run_dir), nxt)
    raise typer.Exit(EXIT_CODES.get(outcome.status, 1))


@app.command("exec")
def exec_cmd(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    model: Optional[list[str]] = typer.Option(None, "--model", help="role=model, repeatable."),
    plain: bool = PLAIN_OPT,
    hidden_tests: Optional[Path] = HIDDEN_OPT,
) -> None:
    """Execute a stored plan in a new git worktree (no merge)."""
    session = ctx.obj
    cfg = _load_cfg(session, model)
    target = _repo_or_exit(session, repo)
    _drive(target, _find_or_exit(target, run_id), cfg, "start", plain=plain, hidden_tests=hidden_tests,
           theme=session.theme, db_path=session.db_path)  # fmt: skip


@app.command()
def resume(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    force: bool = typer.Option(False, "--force", help="Resume even if resume_after is still in the future."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    model: Optional[list[str]] = typer.Option(None, "--model", help="role=model, repeatable."),
    plain: bool = PLAIN_OPT,
) -> None:
    """Continue a started run from its first unfinished step."""
    session = ctx.obj
    cfg = _load_cfg(session, model)
    target = _repo_or_exit(session, repo)
    run_dir = _find_or_exit(target, run_id)
    after = services.resume_blocked_until(load_meta(run_dir), force)
    if after is not None:
        typer.echo(f"Run is paused until {_local(after)} (usage limit). Use --force to try earlier.", err=True)
        raise typer.Exit(3)
    _drive(target, run_dir, cfg, "resume", plain=plain, theme=session.theme, db_path=session.db_path)


@app.command()
def run(
    ctx: typer.Context,
    request: str = typer.Argument(..., help="What you want done."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    scout: bool = typer.Option(False, "--scout", help="Run the scout role first (costs extra quota)."),
    model: Optional[list[str]] = typer.Option(None, "--model", help="role=model, repeatable."),
    plain: bool = PLAIN_OPT,
    hidden_tests: Optional[Path] = HIDDEN_OPT,
) -> None:
    """Plan, then execute, in one go."""
    session = ctx.obj
    cfg = _load_cfg(session, model)
    target = _repo_or_exit(session, repo)
    _or_exit(services.check_run_request, target, hidden_tests)  # refuse before any quota is spent
    r = _planning(services.plan_run, request, target, cfg, lambda name: get_adapter(AgentName(name)), scout=scout,
                  db_path=session.db_path)  # fmt: skip
    _print_plan(r, summary=False)
    _drive(target, r.run_dir, cfg, "start", plain=plain, hidden_tests=hidden_tests, theme=session.theme, db_path=session.db_path)


@app.command()
def approve(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    step: Optional[str] = typer.Option(None, "--step", help="Step id, e.g. s2 (optional if only one waits)."),
    retry: bool = typer.Option(False, "--retry", help="After repair rounds ran out: grant another set of rounds."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    model: Optional[list[str]] = typer.Option(None, "--model", help="role=model, repeatable."),
    plain: bool = PLAIN_OPT,
) -> None:
    """Approve a step that is awaiting approval, then continue the run."""
    session = ctx.obj
    cfg = _load_cfg(session, model)
    target = _repo_or_exit(session, repo)
    _drive(target, _find_or_exit(target, run_id), cfg, "approve", plain=plain, theme=session.theme, db_path=session.db_path,
           step_id=step, retry=retry)  # fmt: skip


@app.command()
def reject(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    step: str = typer.Option(..., "--step", help="Step id, e.g. s2."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
) -> None:
    """Reject a step and stop the run."""
    session = ctx.obj
    cfg = _load_cfg(session, None)
    target = _repo_or_exit(session, repo)
    _drive(target, _find_or_exit(target, run_id), cfg, "reject", theme=session.theme, db_path=session.db_path, step_id=step)


@app.command()
def answer(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    text: str = typer.Argument(..., help="Your answer."),
    step: Optional[str] = typer.Option(None, "--step", help="Step id (optional if only one step waits)."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    model: Optional[list[str]] = typer.Option(None, "--model", help="role=model, repeatable."),
    plain: bool = PLAIN_OPT,
) -> None:
    """Answer a question: re-plan (plan needs input) or re-run the step (step needs input)."""
    session = ctx.obj
    cfg = _load_cfg(session, model)
    target = _repo_or_exit(session, repo)
    run_dir = _find_or_exit(target, run_id)
    meta = load_meta(run_dir)
    if not meta.get("steps") and step is None and meta.get("status") == "needs_input":
        r = _or_exit(_planning, services.answer_plan, target, cfg, run_dir, text, lambda name: get_adapter(AgentName(name)),
                     db_path=session.db_path)  # fmt: skip
        _print_plan(r, summary=True)
        for n in r.next:
            typer.echo(f"Next: {n}")
        return
    _drive(target, run_dir, cfg, "answer", plain=plain, theme=session.theme, db_path=session.db_path, step_id=step, text=text)


@app.command()
def merge(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    allow_main: bool = typer.Option(False, "--allow-main", help="Allow merging into main/master."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
) -> None:
    """Test the merge result first, then merge the run's branch (--no-ff) into the current branch only if the tests pass.
    On a failure your branch and working tree are untouched. Never pushes."""
    target = _repo_or_exit(ctx.obj, repo)
    run_dir = _find_or_exit(target, run_id)
    cfg = _load_cfg(ctx.obj, None)
    stop = _PlanStop()  # Ctrl-C: the 1st press cancels the test run, the 2nd stops now; nothing is merged either way
    previous = _install_sigint(stop)
    try:
        r = _or_exit(services.merge, target, run_dir, allow_main=allow_main, cfg=cfg, cancel=stop.event,
                     log=lambda m: typer.echo(m, err=True))  # fmt: skip
    except KeyboardInterrupt:
        typer.echo("Stopped by you. Nothing was merged; the container and the temporary worktree were removed.", err=True)
        raise typer.Exit(130)
    finally:
        _restore_sigint(previous)
    if r.outcome == "already":
        typer.echo(f"{r.branch} is already part of {r.target}; recorded {r.sha[:8]}. No tests were run.")
        return
    if r.outcome == "cancelled":
        typer.echo(f"Stopped by you. Nothing was merged; {r.target} is still at {r.target_sha[:8]}.", err=True)
        raise typer.Exit(130)
    if r.outcome == "cannot_run":
        what = "SANDBOX ERROR" if target.sandbox == "docker" else "Tests on the merge result: could not run"
        detail = r.tests_detail.rstrip()
        typer.echo(f"{what}: {detail}{'' if detail.endswith(('.', '…')) else '.'} Nothing was merged.", err=True)
        raise typer.Exit(2)
    if r.outcome == "tests_failed":
        typer.echo(f"Tests on the merge result: FAIL ({r.tests_detail})")
        typer.echo(f"Nothing was merged; {r.target} is still at {r.target_sha[:8]}.")
        if r.tests_file:
            typer.echo(f"Full test output: {r.tests_file}")
        typer.echo(f"To merge anyway: read `orch diff {run_dir.name}` first, then `git merge --no-ff {r.branch}`. "
                   "That manual merge runs this repo's git hooks on this machine.")  # fmt: skip
        raise typer.Exit(1)
    typer.echo(f"Tests on the merge result: PASS ({r.tests_detail})")
    typer.echo(f"Merged {r.branch} into {r.target} as {r.sha[:8]} (not pushed).")


@app.command()
def status(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path."),
) -> None:
    """Step table: status, tokens, test result, commit."""
    target = _repo_or_exit(ctx.obj, repo)
    _emit_status(_find_or_exit(target, run_id), target.name, theme=ctx.obj.theme)


@app.command()
def doctor(
    ctx: typer.Context,
    live: bool = typer.Option(False, "--live", help="Also make one tiny 'Reply PONG' call per CLI (uses a little plan quota)."),
) -> None:
    """Check the setup: tools, logins, leftover env vars, config, repos, paths. Exit 1 if anything is wrong."""
    theme = ctx.obj.theme
    console = Console()
    dctx = doctor_mod.Context()
    if dctx.db_path is None:
        dctx.db_path = ctx.obj.db_path  # the same file doctor would pick by default
    checks = doctor_mod.run_checks(dctx)
    if live:
        typer.echo("--live makes one tiny call to claude (sonnet) and one to agy; each costs ~13k-20k tokens of plan quota.")
        if typer.confirm("Make the calls?", default=False):
            checks += doctor_mod.live_checks(lambda name: get_adapter(AgentName(name)))
        else:
            typer.echo("Skipped the live calls.")
    for line in render_doctor(checks, theme):
        console.print(line)
    bad = sum(c.level == doctor_mod.ERR for c in checks)
    warn = sum(c.level == doctor_mod.WARN for c in checks)
    console.print("")
    console.print(Text(f"{len(checks)} checks: {bad} failed, {warn} to look at.",
                       style=theme.style("error" if bad else ("warning" if warn else "success"))))  # fmt: skip
    raise typer.Exit(doctor_mod.exit_code(checks))


sandbox_app = typer.Typer(help="The Docker sandbox for agent-written tests (see docs/sandbox-design.md).")
app.add_typer(sandbox_app, name="sandbox")


@sandbox_app.command("build")
def sandbox_build(
    ctx: typer.Context,
    image: Optional[str] = typer.Option(None, "--image", help="Image name to build (default: sandbox.image in config.yaml)."),
) -> None:
    """Build the sandbox image from the sandbox/ folder. Needs Docker running and network (it pulls python and uv)."""
    cfg = _load_cfg(ctx.obj, None)
    name = image or cfg.sandbox.image
    try:
        out = sandbox_mod.build_image(name)
    except sandbox_mod.SandboxError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2)
    if out.not_found:
        typer.echo("Error: the docker command was not found on PATH. Install and start Docker Desktop.", err=True)
        raise typer.Exit(2)
    if out.timed_out or out.returncode != 0:
        why = "timed out" if out.timed_out else f"exit {out.returncode}"
        typer.echo(f"Error: docker build failed ({why}). Last lines:\n{(out.stderr or out.stdout)[-1500:]}", err=True)
        raise typer.Exit(2)
    typer.echo(f"Built {name}. Check it with: orch sandbox check")


@sandbox_app.command("check")
def sandbox_check(
    ctx: typer.Context,
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
) -> None:
    """Show whether this repo's tests would run in the sandbox, and the exact docker command. Runs nothing."""
    session = ctx.obj
    cfg = _load_cfg(session, None)
    target = _repo_or_exit(session, repo)
    label = target.name or str(target.path)
    if target.sandbox == "off":
        typer.echo(f"repo {label}: WARNING: {OFF_WARNING}")
        typer.echo("Nothing to check. To use the sandbox, remove `sandbox: off` for this repo in config.yaml.")
        return
    typer.echo(f"repo {label}: sandbox docker, image {target.image}")
    st = sandbox_mod.status("docker", target.image, fresh=True)
    if st.state != "ok":
        typer.echo(f"Docker: {sandbox_mod.unavailable_message(st, label, target.image)}", err=True)
        raise typer.Exit(2)
    typer.echo(f"Docker: running (server {st.server}); image present ({st.image_id.removeprefix('sha256:')[:12]})")
    if not target.test_command:
        typer.echo("No test_command for this path, so there is no command to show.")
        return
    try:
        argv = sandbox_mod.test_argv(sandbox_mod.Spec.for_repo(target, cfg.sandbox), target.path, shlex.split(target.test_command),
                                     "dry-run", sandbox_mod.venv_volume_name(target.path, st.image_id), target.env_passthrough,
                                     name="orch-dry-run")  # fmt: skip
    except (sandbox_mod.SandboxError, ValueError) as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2)
    typer.echo("A test run would start (a real run mounts the run's worktree instead of the repo):")
    typer.echo(shlex.join(argv))


@sandbox_app.command("test")
def sandbox_test(
    ctx: typer.Context,
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path. Default: cwd."),
    src: Optional[Path] = typer.Option(None, "--src", help="Run on this folder instead of the repo (a scratch copy)."),
    retest: bool = typer.Option(False, "--retest", help="Run retest_command instead of test_command."),
    timeout: int = typer.Option(600, "--timeout", min=1, help="Seconds before the run is stopped."),
    probe: bool = typer.Option(False, "--probe", help="Also plant four tests that try to escape; all must fail inside."),
) -> None:
    """Run the repo's tests in the sandbox by hand, through the same code a real run uses. No model call, no run folder."""
    session = ctx.obj
    cfg = _load_cfg(session, None)
    target = _repo_or_exit(session, repo)
    label = target.name or str(target.path)
    typer.echo(f"repo {label}: tests in the sandbox, image {target.image}" + (" (escape probe on a scratch copy)" if probe else ""))
    try:
        res = manual_mod.run_manual(target, cfg.sandbox, src=src, retest=retest, timeout_s=timeout, probe=probe,
                                    log=lambda m: typer.echo(m, err=True))  # fmt: skip
    except manual_mod.ManualError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(2)
    except KeyboardInterrupt:
        typer.echo("Stopped by you. The container of this test run was removed.", err=True)
        raise typer.Exit(130)
    if res.run.stdout:
        typer.echo(res.run.stdout.rstrip("\n"))
    if res.run.stderr.strip():
        typer.echo(res.run.stderr.rstrip("\n"), err=True)
    for kind, how in res.blocked:
        typer.echo(f"  blocked ({kind}): {how}")
    typer.echo(res.message, err=res.verdict in ("error", "cancelled"))
    raise typer.Exit(res.exit_code)


@app.command()
def diff(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    step: Optional[str] = typer.Option(None, "--step", help="Only this step, e.g. s1."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path."),
) -> None:
    """Show the diff of a run (base..branch) or of one step."""
    target = _repo_or_exit(ctx.obj, repo)
    for part in _or_exit(services.diff_run, target, _find_or_exit(target, run_id), step):
        typer.echo((part.header or "") + part.text)


@app.command()
def clean(
    ctx: typer.Context,
    run_id: str = typer.Argument(..., help="Run id or a unique prefix."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Configured repo name or a path."),
) -> None:
    """Remove the run's worktree. The branch is kept."""
    target = _repo_or_exit(ctx.obj, repo)
    r = _or_exit(services.clean_run, target, _find_or_exit(target, run_id))
    if not r.executed:
        typer.echo("Nothing to clean: the run was never executed.")
    elif r.removed:
        typer.echo(f"Removed worktree {r.worktree}; branch {r.branch} kept.")
    else:
        typer.echo("No worktree to remove.")


if __name__ == "__main__":
    app()
