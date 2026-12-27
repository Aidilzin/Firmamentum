"""The run commands of the shell: /run /plan /exec /resume /approve /answer /reject.

Thin on purpose. Each one parses its arguments, resolves the run and the step with the same services the one-shot commands use,
asks the question the registry names, and hands a `Job` to the run controller. The job runs on a worker thread; what it returns is
printed on the main thread by the `present_*` functions here. Nothing in this module starts a process of its own."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .. import report, services
from ..config import ConfigError
from ..executor import ExecOutcome
from ..plan import format_plan
from ..runs import load_meta
from ..theme import demon_name
from ..ui import render_stop_panel
from ..view import fmt_tokens, stop_info
from .console import ShellConsole
from .controller import BusyError, Job, JobContext
from .draw import Drawn
from .parse import Command
from .registry import REGISTRY
from .quick import slash_line
from .runlines import result_text
from .state import ShellSession
from .types import Confirm

BUSY = "a run is active: /status shows it, /stop stops it."
VERBS = {"planner": "plans", "builder": "builds", "reviewer": "reviews"}


@dataclass
class JobResult:
    """What a job's worker returns: a planning result, an execution outcome, or both (`/run`), or the message of a refusal."""

    run_dir: Path | None = None
    plan: services.PlanResult | None = None
    outcome: ExecOutcome | None = None
    error: str | None = None
    show_plan: bool = True  # the plan text still has to be shown (a /run shows it between planning and building)
    summary: bool = False


# ---- what a command needs ----


@dataclass
class Prepared:
    cfg: object
    target: object
    db_path: Path
    hidden_tests: Path | None


def prepare(shell: ShellSession, cmd: Command, models: bool = True) -> Prepared:
    """The config (with this command's --model overrides, for this command only) and the repo, copied for the worker."""
    session = shell.session
    before = session.overrides
    session.set_overrides([*before, *cmd.values("--model")] if models else list(before))
    try:
        snap = session.snapshot((cmd.values("--repo") or (None,))[0])
    finally:
        session.set_overrides(list(before))  # `--model` on a command is for that command; /model is what lasts
    hidden = cmd.values("--hidden-tests")
    return Prepared(snap.config, snap.repo, snap.db_path, Path(hidden[0]) if hidden else None)


def preview_lines(cfg, theme) -> list[str]:
    """`Laplace (opus) plans, Maxwell (sonnet) builds, Loschmidt (sonnet) reviews. About 150k to 300k tokens.`"""
    p = services.run_preview(cfg)
    who = ", ".join(f"{demon_name(role)} ({_model_word(label)}) {VERBS[role]}" for role, label in p.roles)
    return [f"{who}. About {fmt_tokens(p.tokens_low)} to {fmt_tokens(p.tokens_high)} tokens."]


def _model_word(label: str) -> str:
    agent, _, model = label.partition(":")
    return agent if model in ("", "default") else model


def _busy(shell: ShellSession, console: ShellConsole) -> bool:
    c = shell.controller
    if c is not None and c.active:
        console.line(BUSY, "warning")
        return True
    return False


def _ask(console: ShellConsole, confirm: Confirm, question: str) -> bool:
    if confirm(question):
        return True
    console.line("Not run. Nothing was spent.", "dim")
    return False


# ---- the commands ----


def run_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd)
    services.check_run_request(p.target, p.hidden_tests)  # refuse before a question: no test command, no Docker, visible hidden tests
    task = cmd.text
    console.lines(preview_lines(p.cfg, shell.session.theme), "dim")
    if not _ask(console, confirm, cmd.spec.confirm or "This uses plan quota."):
        return True
    start_plan_and_exec(shell, console, task, p, scout=cmd.flag("--scout"))
    return True


def start_plan_and_exec(shell: ShellSession, console: ShellConsole, task: str, p: Prepared, scout: bool = False, execute: bool = True) -> None:
    """Plan `task`, then (when `execute`) build the plan, as one job."""
    get_adapter = shell.get_adapter

    def work(ctx: JobContext) -> JobResult:
        r = services.plan_run(task, p.target, p.cfg, get_adapter, scout=scout, cancel=ctx.cancel, db_path=p.db_path,
                              activity=ctx.activity)
        ctx.show("", run_id=r.run_dir.name)  # the run exists now: it is the current one
        if r.outcome.plan is None or r.outcome.plan.needs_input or not execute:
            return JobResult(r.run_dir, plan=r, summary=not execute)
        ctx.show(f"Run: {r.run_dir.name}\n{format_plan(r.outcome.plan)}", private=True)
        return _execute(ctx, shell, p, r.run_dir, "start", JobResult(r.run_dir, plan=r, show_plan=False))

    shell.controller.start(Job("run" if execute else "plan", work, lambda res: present(shell, console, res, p)))


def plan_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd)
    if not _ask(console, confirm, cmd.spec.confirm or "This uses plan quota."):
        return True
    start_plan_and_exec(shell, console, cmd.text, p, scout=cmd.flag("--scout"), execute=False)
    return True


def _execute(ctx: JobContext, shell: ShellSession, p: Prepared, run_dir: Path, action: str, result: JobResult, **kw) -> JobResult:
    """Drive the executor on the worker thread. A refusal (a stopped Docker, a wrong state) is the result, not an exception."""
    try:
        ex = services.build_executor(p.target, run_dir, p.cfg, shell.get_adapter, log=ctx.log, on_event=ctx.on_event,
                                     hidden_tests=p.hidden_tests, cancel=ctx.cancel, db_path=p.db_path, notice=ctx.notice)  # fmt: skip
        ctx.attach(ex)
        result.outcome = services.drive(ex, action, **kw)
    except services.ServiceError as e:
        result.error = e.message
    return result


def _exec_job(shell: ShellSession, console: ShellConsole, label: str, p: Prepared, run_dir: Path, action: str, **kw) -> None:
    def work(ctx: JobContext) -> JobResult:
        return _execute(ctx, shell, p, run_dir, action, JobResult(run_dir), **kw)

    shell.controller.start(Job(label, work, lambda res: present(shell, console, res, p), run_id=run_dir.name))


def exec_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd)
    run_dir = shell.find_run_dir(cmd.args[0] if cmd.args else None, (cmd.values("--repo") or (None,))[0])
    services.check_run_request(p.target, p.hidden_tests)
    console.lines(preview_lines(p.cfg, shell.session.theme), "dim")
    if _ask(console, confirm, cmd.spec.confirm or "This uses plan quota."):
        _exec_job(shell, console, "exec", p, run_dir, "start")
    return True


def resume_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd)
    run_dir = shell.find_run_dir(cmd.args[0] if cmd.args else None, (cmd.values("--repo") or (None,))[0])
    after = services.resume_blocked_until(load_meta(run_dir), cmd.flag("--force"))
    if after is not None:
        console.line(f"Run is paused until {report.local(after)} (usage limit). /resume --force tries earlier.", "warning")
        return True
    if _ask(console, confirm, cmd.spec.confirm or "This uses plan quota."):
        _exec_job(shell, console, "resume", p, run_dir, "resume")
    return True


def _current_run(shell: ShellSession, cmd: Command) -> Path:
    return shell.find_run_dir(None, (cmd.values("--repo") or (None,))[0])


def approve_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd)
    run_dir = _current_run(shell, cmd)
    step = cmd.args[0] if cmd.args else services.waiting_step(load_meta(run_dir), ("awaiting_approval",))
    if _ask(console, confirm, f"Approve {step} and continue the run? This uses plan quota."):
        _exec_job(shell, console, "approve", p, run_dir, "approve", step_id=step, retry=cmd.flag("--retry"))
    return True


def reject_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd, models=False)
    run_dir = _current_run(shell, cmd)
    step = cmd.args[0] if cmd.args else services.waiting_step(load_meta(run_dir), ("awaiting_approval", "needs_input"))
    if _ask(console, confirm, f"Reject {step} and stop the run?"):
        _exec_job(shell, console, "reject", p, run_dir, "reject", step_id=step)
    return True


def answer_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd)
    run_dir = _current_run(shell, cmd)
    meta = load_meta(run_dir)
    args = list(cmd.args)
    step = args.pop(0) if len(args) > 1 and args[0] in (meta.get("steps") or {}) else None  # `/answer s2 text` or `/answer text`
    text = " ".join(args)
    if not text:
        console.line('Usage: /answer [step] <text...>', "warning")
        return True
    if not _ask(console, confirm, "This sends your answer and uses plan quota."):
        return True
    if services.answer_target(meta, step) == "plan":
        get_adapter = shell.get_adapter

        def plan_work(ctx: JobContext) -> JobResult:
            r = services.answer_plan(p.target, p.cfg, run_dir, text, get_adapter, cancel=ctx.cancel, db_path=p.db_path,
                                     activity=ctx.activity)
            return JobResult(run_dir, plan=r, summary=True)

        shell.controller.start(Job("answer", plan_work, lambda res: present(shell, console, res, p), run_id=run_dir.name))
    else:
        step = step or services.waiting_step(meta, ("needs_input",))
        _exec_job(shell, console, "answer", p, run_dir, "answer", step_id=step, text=text)
    return True


# ---- what a finished job says (main thread) ----


def present(shell: ShellSession, console: ShellConsole, res: JobResult, p: Prepared) -> None:
    if res.error:
        console.error(res.error)
    if res.plan is not None and res.outcome is None and not res.error:
        _present_plan(shell, console, res)
    if res.outcome is not None:
        _present_outcome(shell, console, res)


def _next_lines(shell: ShellSession, actions) -> list[str]:
    repo = shell.session.repo_arg
    return [slash_line(a, shell.run_id, repo) for a in actions]


def _present_plan(shell: ShellSession, console: ShellConsole, res: JobResult) -> None:
    r = res.plan
    console.line(f"Run: {r.run_dir.name}")
    outcome = r.outcome
    if outcome.plan is None:
        console.line(f"Details: {r.run_dir / 'planner_raw.json'}  [{outcome.total_tokens} tokens]", "dim")
        console.error(str(outcome.error))
    else:
        with console.private("[plan not recorded]"):
            console.line(format_plan(outcome.plan))
        if res.summary:
            console.line(f"[{r.meta['status']} | {outcome.total_tokens} tokens | {len(outcome.results)} call(s)]", "dim")
    for line in _next_lines(shell, r.next):
        console.line(f"Next: {line}", "dim")
    if r.meta.get("status") == "needs_input":
        shell.controller.pause("needs_input", None)  # the plan itself needs an answer


def _present_outcome(shell: ShellSession, console: ShellConsole, res: JobResult) -> None:
    o, run_dir = res.outcome, res.run_dir
    attr = "success" if o.status == "done" else "warning" if o.status in ("awaiting_approval", "needs_input", "paused", "cancelled") else "error"
    console.line(f"Result: {result_text(o.status, o.step_id, o.message)}", attr)
    meta = load_meta(run_dir)
    nxt = _next_lines(shell, services.next_actions(meta, run_dir, shell.session.repo().name))
    if o.status in services.WAITING_FOR_YOU:
        shell.controller.pause(o.status, o.step_id)
    if o.status != "done":
        info, status = stop_info(o.status, o.step_id, o.message, meta, nxt), o.status
        console.print(Drawn(lambda theme, width: render_stop_panel(info, status, theme)))
    else:
        for line in nxt:
            console.line(f"Next: {line}", "dim")


# ---- /merge, /ask, /sandbox test ----


@dataclass
class CallResult:
    """What the worker of merge, ask and sandbox test returns, as lines to print: (text, is_error)."""

    lines: list[tuple[str, bool]]
    private: bool = False  # shown, but not recorded in the transcript (agent text, test output)
    ok: bool = True


def _print_lines(console: ShellConsole, res: CallResult) -> None:
    def show() -> None:
        for text, is_error in res.lines:
            console.line(text, "error" if is_error else None)

    if res.private:
        with console.private("[output not recorded]"):
            show()
    else:
        show()


def _call_job(shell: ShellSession, console: ShellConsole, label: str, work, run_id: str | None = None, title: str = "") -> None:
    def done(res) -> None:
        if isinstance(res, str):
            console.error(res)
        else:
            _print_lines(console, res)

    shell.controller.start(Job(label, work, done, run_id=run_id, title=title))


def merge_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd, models=False)
    run_dir = shell.find_run_dir(cmd.args[0] if cmd.args else None, (cmd.values("--repo") or (None,))[0])
    if not _ask(console, confirm, cmd.spec.confirm or "Merge?"):  # the default is No: Enter merges nothing
        return True

    def work(ctx: JobContext):
        try:
            r = services.merge(p.target, run_dir, allow_main=cmd.flag("--allow-main"), cfg=p.cfg, log=ctx.log, cancel=ctx.cancel)
        except services.ServiceError as e:
            return e.message
        return CallResult(report.merge_lines(r, run_dir.name, p.target.sandbox == "docker"), ok=r.outcome in ("merged", "already"))

    _call_job(shell, console, "merge", work)
    return True


def ask_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    agents = cmd.values("--agent")
    if not agents or agents[0] not in ("claude", "agy"):
        console.line("Usage: /ask --agent claude|agy [--model m] <prompt...>", "warning")
        return True
    p = prepare(shell, cmd, models=False)
    models = cmd.values("--model")
    if not _ask(console, confirm, cmd.spec.confirm or "This makes one call and uses plan quota."):
        return True
    agent, prompt, model = agents[0], cmd.text, (models[0] if models else None)

    def work(ctx: JobContext):
        listener = ctx.activity("ask", "")
        r = services.ask(agent, prompt, model=model, cwd=p.target.path, db_path=p.db_path, get_adapter=shell.get_adapter,
                         cancel=ctx.cancel, on_event=listener)
        listener.flush()
        return CallResult(report.ask_lines(r), private=True, ok=r.ok)

    _call_job(shell, console, "ask", work, title=f"ask {agent}")
    return True


def sandbox_test_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if _busy(shell, console):
        return True
    p = prepare(shell, cmd, models=False)
    flags = {k: (cmd.values(k) or [None])[0] for k in ("--src", "--timeout")}
    try:
        timeout = int(flags["--timeout"]) if flags["--timeout"] else 600
    except ValueError:
        console.error("--timeout takes a number of seconds")
        return True
    src = Path(flags["--src"]) if flags["--src"] else None
    label = p.target.name or str(p.target.path)
    console.line(f"repo {label}: tests in the sandbox, image {p.target.image}" + (" (escape probe on a scratch copy)" if cmd.flag("--probe") else ""), "dim")

    def work(ctx: JobContext):
        try:
            res = services.sandbox_test(p.target, p.cfg, src=src, retest=cmd.flag("--retest"), timeout_s=timeout, probe=cmd.flag("--probe"),
                                        log=ctx.log, cancel=ctx.cancel)  # fmt: skip
        except services.ServiceError as e:
            return e.message
        return CallResult(report.sandbox_test_lines(res), private=True, ok=res.exit_code == 0)

    _call_job(shell, console, "sandbox test", work)
    return True


# ---- a task typed without a slash ----

TASK_QUESTION = "Run this task? [r]un  [p]lan  [N]o"


def task(shell: ShellSession, text: str, console: ShellConsole) -> None:
    """Free text is a task. It is never run without a question: `r` plans and builds, `p` only plans, anything else (Enter,
    Ctrl-C, Ctrl-D, a typo) is No. There is no second confirmation after `r` or `p`."""
    if _busy(shell, console):
        return
    p = prepare(shell, Command(REGISTRY["run"]))
    try:
        services.check_run_request(p.target, None)
    except services.ServiceError as e:
        console.error(e.message)
        console.line("/plan <task> still works: planning runs no tests.", "dim")
        return
    console.lines(preview_lines(p.cfg, shell.session.theme), "dim")
    answer = shell.choose(TASK_QUESTION)
    if answer in ("r", "run"):
        start_plan_and_exec(shell, console, text, p)
    elif answer in ("p", "plan"):
        start_plan_and_exec(shell, console, text, p, execute=False)
    else:
        console.line("Not run. Nothing was spent.", "dim")


def stop_cmd(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    """/stop: the same as Esc. The finished steps are kept; /resume continues."""
    c = shell.controller
    if c is None or not c.active:
        console.line("No run is active.", "dim")
    else:
        c.stop()
        console.line("Stopping: the current step is saved and /resume continues it. Ctrl-C again stops now.", "warning")
    return True
