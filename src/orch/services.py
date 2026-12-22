"""The work behind the commands, as functions that return data.

Nothing here prints, reads the terminal or exits: the one-shot commands (cli.py) and the shell are both thin printers
over this module. An expected refusal is raised as `ServiceError`, which carries the text and the one-shot exit code."""

from __future__ import annotations

import re
import shlex
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import budget, runlock, sandbox, sandbox_manual, versions, workspace
from .adapters.base import AgentAdapter, AgentRequest, AgentResult, AgentStreamEvent
from .config import Config, ResolvedRepo
from .events import CallActivity, RunEvent
from .executor import ExecError, ExecOutcome, Executor, check_hidden_tests
from .merge import MergeError, MergeResult, merge_run
from .planner import PlannerOutcome, cancelled_outcome, make_plan
from .plan import Plan
from .runs import RunInfo, RunNotFound, atomic_write, create_run, find_run, is_stale, list_runs, load_meta, load_plan, save_outcome, write_meta
from .streamfiles import remove_streams
from .view import parse_utc

EXIT_CODES = {"done": 0, "failed": 1, "needs_input": 2, "awaiting_approval": 2, "paused": 3, "rejected": 1, "cancelled": 130}
STOPPED_STATUSES = ("awaiting_approval", "needs_input", "failed")


class ServiceError(Exception):
    """An expected refusal (bad state, bad argument, git problem). Printers show `Error: {message}` and use `code`."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.message, self.code = message, code


# ---------- what the human should do next ----------

_COMMANDS = {
    "answer_plan": 'answer {run_id} "<your answer>"',
    "answer_step": 'answer {run_id} --step {step} "<your answer>"',
    "approve": "approve {run_id} --step {step}",
    "approve_retry": "approve {run_id} --step {step} --retry",
    "reject": "reject {run_id} --step {step}",
    "resume": "resume {run_id}",
    "diff_step": "diff {run_id} --step {step}",
    "diff_run": "diff {run_id}",
    "merge": "merge {run_id}",
    "exec": "exec {run_id}",
    "plan_again": "plan {text}",
}
_ALWAYS_COMMENTED = ("approve", "approve_retry", "answer_step")  # the reason is printed even when it is missing


def _quoted(text: str) -> str:
    """One shell argument on one line: whitespace runs become one space, double quotes are escaped."""
    return '"' + " ".join(text.split()).replace('"', chr(92) + '"') + '"'


@dataclass(frozen=True)
class NextAction:
    """One thing the human can do next. `str()` is the line the one-shot commands print after `Next: `."""

    kind: str  # a key of _COMMANDS, or step_failed (no command: the step cannot be continued)
    run_id: str
    step: str | None = None
    reason: str | None = None  # the text after `#`
    repo: str | None = None  # configured repo name: adds ` --repo NAME`
    alt: NextAction | None = None  # reject (beside approve), merge (after diff_run)
    path: Path | None = None  # step_failed: where the step's files are
    text: str | None = None  # plan_again: the original request

    @property
    def command(self) -> str | None:
        """The exact command line, or None when there is nothing to run."""
        template = _COMMANDS.get(self.kind)
        if template is None:
            return None
        words = template.format(run_id=self.run_id, step=self.step, text=_quoted(self.text or ""))
        return f"orch {words}" + (f" --repo {self.repo}" if self.repo else "")

    def __str__(self) -> str:
        if self.kind == "step_failed":
            return f"(step {self.step} failed: {self.reason}; see {self.path}; start a new run)"
        if self.kind in ("approve", "approve_retry"):
            return f"{self.command}   # {self.reason}  (or: {self.alt.command})"  # type: ignore[union-attr]
        if self.kind == "diff_run":
            return f"{self.command}   # {self.reason}, then: {self.alt.command}"  # type: ignore[union-attr]
        if self.reason is None and self.kind not in _ALWAYS_COMMENTED:
            return str(self.command)
        return f"{self.command}   # {self.reason}"


def next_actions(meta: dict, run_dir: Path, repo_name: str | None = None) -> list[NextAction]:
    """What the human should do next, one action per stopped step. `run_dir` is needed for two facts that are not in
    `meta`: whether the worktree still exists, and whether a live process holds the run."""
    rid = run_dir.name
    repo = repo_name or None

    def act(kind: str, step: str | None = None, reason: str | None = None, **kw) -> NextAction:
        return NextAction(kind, rid, step, reason, repo, **kw)

    steps: dict = meta.get("steps") or {}
    if meta.get("status") == "needs_input" and not steps:
        return [act("answer_plan", reason="the plan needs an answer")]
    out: list[NextAction] = []
    for sid, st in steps.items():
        status, stage = st["status"], st.get("stage")
        if status == "awaiting_approval" and stage == "repairs_exhausted":
            out.append(act("approve_retry", sid, "another set of repair rounds", alt=act("reject", sid)))
        elif status == "awaiting_approval":
            out.append(act("approve", sid, st.get("rule"), alt=act("reject", sid)))
        elif status == "needs_input":
            out.append(act("answer_step", sid, st.get("question")))
        elif status == "failed":
            out.append(act("step_failed", sid, st.get("error"), path=run_dir / "steps" / sid))
        elif status == "pending" and stage == "sandbox":
            out.append(act("resume", reason=f"after you fix the sandbox: {st.get('error')}"))
        elif status == "pending" and st.get("error") == "rate limited":
            out.append(act("resume", reason="after the usage limit resets"))
        elif status == "pending" and st.get("error") == "cancelled":
            out.append(act("resume", reason="stopped by you"))
    ex = meta.get("exec") or {}
    if ex.get("worktree") and Path(ex["worktree"]).is_dir():
        for sid, st in steps.items():
            if st["status"] in STOPPED_STATUSES and not st.get("commit"):
                out.append(act("diff_step", sid, "the uncommitted change of this step"))
    if meta.get("status") in ("paused", "cancelled") and not out:
        out.append(act("resume"))
    if is_stale(run_dir, meta):
        out.append(act("resume", reason="the run died mid-step"))
    if meta.get("status") == "done" and not meta.get("merged_sha"):
        out.append(act("diff_run", reason="review", alt=act("merge")))
    return out


# ---------- reading what is stored ----------


def run_list(target: ResolvedRepo) -> list[RunInfo]:
    """The repo's runs, newest first."""
    return list_runs(target.path)


def stored_plan(target: ResolvedRepo, run_id: str) -> tuple[Path, Plan | None]:
    """The run folder for an id or unique prefix, and its stored plan (None when the run has none)."""
    try:
        run_dir = find_run(target.path, run_id)
    except RunNotFound as e:
        raise ServiceError(str(e)) from e
    return run_dir, load_plan(run_dir)


def parse_window(text: str) -> timedelta:
    """`5h`, `24h`, `7d`, `30m` as a timedelta; ValueError for anything else."""
    m = re.fullmatch(r"\s*(\d+)\s*([mhd])\s*", text.lower())
    if not m or int(m.group(1)) == 0:
        raise ValueError(f"bad --window {text!r}; use a number and m, h or d, e.g. 5h, 24h, 7d")
    key = {"m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
    return timedelta(**{key: int(m.group(1))})


@dataclass
class UsageReport:
    since: datetime
    agents: list[budget.AgentSummary]
    models: list[budget.ModelSummary]
    cancelled: int  # calls cancelled before their tokens were known


def usage_report(since: datetime, db_path: Path | None = None) -> UsageReport:
    return UsageReport(since, budget.summary(since, db_path), budget.summary_by_model(since, db_path),
                       budget.unknown_token_calls(since, db_path))  # fmt: skip


def cooldown_list(db_path: Path | None = None) -> list[budget.Cooldown]:
    return budget.active_cooldowns(db_path=db_path)


def cooldown_clear(agent: str | None = None, db_path: Path | None = None) -> int:
    return budget.clear_cooldowns(agent, db_path)


def version_info() -> list[tuple[str, str]]:
    """(name, version) for orch, claude and agy, as `orch version` prints them."""
    return [("orch", versions.orch_version())] + [(n, versions.cli_version(n)) for n in ("claude", "agy")]


@dataclass
class SandboxCheck:
    lines: list[tuple[str, bool]]  # (text, True when the one-shot command prints it to stderr)
    code: int = 0  # the one-shot exit code


def sandbox_check(target: ResolvedRepo, cfg: Config) -> SandboxCheck:
    """What `orch sandbox check` says: whether this repo's tests would run in the sandbox, and the exact docker command.
    Asks the engine, runs nothing."""
    out: list[tuple[str, bool]] = []
    label = target.name or str(target.path)
    if target.sandbox == "off":
        out.append((f"repo {label}: WARNING: {sandbox.OFF_WARNING}", False))
        out.append(("Nothing to check. To use the sandbox, remove `sandbox: off` for this repo in config.yaml.", False))
        return SandboxCheck(out)
    out.append((f"repo {label}: sandbox docker, image {target.image}", False))
    st = sandbox.status("docker", target.image, fresh=True)
    if st.state != "ok":
        out.append((f"Docker: {sandbox.unavailable_message(st, label, target.image)}", True))
        return SandboxCheck(out, 2)
    out.append((f"Docker: running (server {st.server}); image present ({st.image_id.removeprefix('sha256:')[:12]})", False))
    if not target.test_command:
        out.append(("No test_command for this path, so there is no command to show.", False))
        return SandboxCheck(out)
    try:
        argv = sandbox.test_argv(sandbox.Spec.for_repo(target, cfg.sandbox), target.path, shlex.split(target.test_command),
                                 "dry-run", sandbox.venv_volume_name(target.path, st.image_id), target.env_passthrough,
                                 name="orch-dry-run")  # fmt: skip
    except (sandbox.SandboxError, ValueError) as e:
        out.append((f"Error: {e}", True))
        return SandboxCheck(out, 2)
    out.append(("A test run would start (a real run mounts the run's worktree instead of the repo):", False))
    out.append((shlex.join(argv), False))
    return SandboxCheck(out)


# ---------- diff, merge, clean ----------


@dataclass
class DiffPart:
    """One piece of a diff. `header` marks changes that are not committed yet (a stopped step)."""

    text: str
    header: str | None = None


def _uncommitted_header(sid: str, st: dict) -> str:
    return f"# step {sid} ({st.get('status')}): UNCOMMITTED changes in the worktree (git diff HEAD plus new files)\n"


def diff_run(target: ResolvedRepo, run_dir: Path, step: str | None = None) -> list[DiffPart]:
    """The diff of a run (base..branch, then the uncommitted change of each stopped step) or of one step."""
    meta = load_meta(run_dir)
    ex = meta.get("exec")
    if not ex:
        raise ServiceError("this run was never executed.")
    steps: dict = meta.get("steps") or {}
    wt = Path(ex["worktree"])
    try:
        if step:
            s = steps.get(step)
            if s is None:
                raise ServiceError(f"no step {step!r}")
            if s.get("commit"):
                return [DiffPart(workspace.diff(target.path, f"{s['commit']}^", s["commit"]))]
            if wt.is_dir():
                return [DiffPart(workspace.diff_uncommitted(wt), _uncommitted_header(step, s))]
            return [DiffPart(f"(step {step} has no commit)")]
        parts = [DiffPart(workspace.diff(target.path, ex["base_sha"], ex["branch"]))]
        for sid, s in steps.items():  # stopped steps have changes that are not committed yet
            if s.get("status") in STOPPED_STATUSES and not s.get("commit") and wt.is_dir():
                parts.append(DiffPart(workspace.diff_uncommitted(wt), _uncommitted_header(sid, s)))
        return parts
    except workspace.WorkspaceError as e:
        raise ServiceError(str(e)) from e


def merge(
    target: ResolvedRepo, run_dir: Path, allow_main: bool = False, *, cfg: Config | None = None,
    log: Callable[[str], None] = lambda m: None, cancel: threading.Event | None = None,
) -> MergeResult:  # fmt: skip
    """Build the merge result, test it, and move the current branch only if the tests pass. Never pushes."""
    try:
        return merge_run(target, run_dir, allow_main=allow_main, cfg=cfg, log=log, cancel=cancel)
    except (MergeError, workspace.WorkspaceError, RunNotFound) as e:
        raise ServiceError(str(e)) from e


@dataclass
class CleanResult:
    executed: bool  # False: the run never had a worktree
    removed: bool = False
    worktree: str | None = None
    branch: str | None = None
    streams: int = 0  # saved agent stream files that were deleted

    @property
    def streams_line(self) -> str:
        return f"Removed {self.streams} saved agent stream file{'' if self.streams == 1 else 's'}."


def clean_run(target: ResolvedRepo, run_dir: Path) -> CleanResult:
    """Remove the run's worktree and saved agent streams. The branch and the rest of the run folder are kept."""
    ex = load_meta(run_dir).get("exec")
    if not ex:
        return CleanResult(executed=False, streams=_remove_streams(run_dir))
    try:
        removed = workspace.remove(target.path, ex["repo_name"], run_dir.name, Path(ex["worktree"]))
    except workspace.WorkspaceError as e:
        raise ServiceError(str(e)) from e
    return CleanResult(True, removed, ex["worktree"], ex["branch"], _remove_streams(run_dir))


def _remove_streams(run_dir: Path) -> int:
    """A run that a process holds is still writing its streams: they are left alone."""
    return 0 if runlock.holder(run_dir) is not None else remove_streams(run_dir)


# ---------- executing a run ----------

DRIVE_ACTIONS = ("start", "resume", "approve", "reject", "answer")


def build_executor(
    target: ResolvedRepo,
    run_dir: Path,
    cfg: Config,
    get_adapter: Callable[[str], AgentAdapter],
    *,
    log: Callable[[str], None],
    on_event: Callable[[RunEvent], None] | None = None,
    hidden_tests: Path | None = None,
    cancel: threading.Event | None = None,
    db_path: Path | None = None,
    notice: Callable[[str], None] | None = None,
) -> Executor:
    """The executor for one run. The caller owns the view (`log`, `on_event`) and the stop handling
    (`ex.cancel()`, `ex.stop_now()`), then hands the executor to `drive`."""
    return Executor(target, run_dir, cfg, get_adapter, log=log, on_event=on_event, hidden_tests=hidden_tests, cancel=cancel, db_path=db_path, notice=notice)


RUNS_AGENT_CODE = ("start", "resume", "approve", "answer")  # actions that can run the repo's tests; `reject` cannot


def check_sandbox(target: ResolvedRepo) -> None:
    """Refuse (before a worktree, a model call or a test run) when the repo wants Docker and Docker is not there.
    Asks the engine again every time; there is no fallback to running on this machine (see sandbox.require)."""
    try:
        sandbox.require(target)
    except sandbox.SandboxUnavailable as e:
        raise ServiceError(str(e), 2) from e


def drive(ex: Executor, action: str = "start", **kw) -> ExecOutcome:
    """Run one executor action (start, resume, approve, reject, answer) until the run stops. Blocks."""
    if action not in DRIVE_ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    if action in RUNS_AGENT_CODE:
        check_sandbox(ex.repo)  # right before the run starts, so a stopped engine is caught on resume and approve too
    try:
        return getattr(ex, action)(**kw)
    except (ExecError, workspace.WorkspaceError, RunNotFound) as e:
        raise ServiceError(str(e), 2) from e


def resume_blocked_until(meta: dict, force: bool = False, now: datetime | None = None) -> datetime | None:
    """When a paused run may be resumed, if that is still in the future and `force` is not set; else None."""
    after = parse_utc(meta.get("resume_after")) if meta.get("status") == "paused" else None
    if after is None or force or after <= (now or datetime.now(timezone.utc)):
        return None
    return after


# ---------- planning ----------

PLAN_EXIT_CODES = {"planned": 0, "needs_input": 2, "failed": 1, "paused": 3, "cancelled": 130}


@dataclass
class PlanResult:
    """A planning attempt: the stored run, what the planner returned, and what to do next."""

    run_dir: Path
    outcome: PlannerOutcome
    meta: dict
    next: list[NextAction] = field(default_factory=list)

    @property
    def state(self) -> str:
        """planned | needs_input | failed | paused (every entry is rate limited) | cancelled."""
        if self.outcome.plan is not None:
            return "needs_input" if self.outcome.plan.needs_input else "planned"
        if self.outcome.cancelled:
            return "cancelled"
        return "paused" if self.outcome.paused else "failed"

    @property
    def exit_code(self) -> int:
        return PLAN_EXIT_CODES[self.state]


def planned_models(outcome: PlannerOutcome, cfg: Config, roles: list[str]) -> dict[str, str]:
    """Entry that actually served each role (falls back to the first configured entry when no call was made)."""
    used = {r["role"]: r["entry"] for r in outcome.routes}
    return {r: used.get(r) or cfg.roles[r][0].label for r in roles}


def _plan_next(outcome: PlannerOutcome, meta: dict, run_dir: Path, repo_name: str | None) -> list[NextAction]:
    if outcome.plan is None:
        return []
    if outcome.plan.needs_input:
        return next_actions(meta, run_dir, repo_name)
    return [NextAction("exec", run_dir.name, repo=repo_name or None)]


ActivityFactory = Callable[[str, str], CallActivity]  # (role, run_id) -> the `on_event` of that role's next call


def _make_plan(request, target, cfg, get_adapter, *, run_dir: Path, use_scout: bool = False, cancel=None, db_path=None,
               activity: ActivityFactory | None = None) -> PlannerOutcome:
    """make_plan, with a raw interrupt (second Ctrl-C) turned into the cancelled outcome so the run is always stored."""
    try:
        for_role = (lambda role: activity(role, run_dir.name)) if activity else None
        return make_plan(request, target, cfg, get_adapter, use_scout=use_scout, cancel=cancel, db_path=db_path,
                         activity=for_role, streams=run_dir)
    except KeyboardInterrupt:
        if cancel is not None:
            cancel.set()
        return cancelled_outcome()


def check_run_request(target: ResolvedRepo, hidden_tests: Path | None = None) -> None:
    """Refuse `run` before any quota is spent: no test command, a hidden-tests folder the builder could see, or a
    sandboxed repo with no Docker."""
    if not target.test_command:
        raise ServiceError("this repo has no test_command in config.yaml; refusing to run.", 2)
    if hidden_tests is not None:
        try:
            check_hidden_tests(hidden_tests, target.path)
        except ExecError as e:
            raise ServiceError(str(e), 2) from e
    check_sandbox(target)


def plan_run(
    request: str,
    target: ResolvedRepo,
    cfg: Config,
    get_adapter: Callable[[str], AgentAdapter],
    *,
    scout: bool = False,
    cancel: threading.Event | None = None,
    db_path: Path | None = None,
    activity: ActivityFactory | None = None,
) -> PlanResult:
    """Create a run, ask the planner (after an optional scout) and store what came back.

    A cancelled planning is stored as `failed` (there is no plan to resume); the next action is to plan again."""
    run_dir = create_run(target.path, request)
    outcome = _make_plan(request, target, cfg, get_adapter, run_dir=run_dir, use_scout=scout, cancel=cancel, db_path=db_path,
                         activity=activity)
    models = planned_models(outcome, cfg, (["scout"] if scout else []) + ["planner"])
    meta = save_outcome(run_dir, outcome, models)
    if outcome.cancelled:
        again = NextAction("plan_again", run_dir.name, reason="planning was cancelled; this starts a new run",
                           repo=target.name or None, text=request)  # fmt: skip
        return PlanResult(run_dir, outcome, meta, [again])
    return PlanResult(run_dir, outcome, meta, _plan_next(outcome, meta, run_dir, target.name))


def answer_plan(
    target: ResolvedRepo,
    cfg: Config,
    run_dir: Path,
    text: str,
    get_adapter: Callable[[str], AgentAdapter],
    *,
    cancel: threading.Event | None = None,
    db_path: Path | None = None,
    activity: ActivityFactory | None = None,
) -> PlanResult:
    """Answer the planner's question and plan again.

    When the new attempt gives no plan (it failed, was cancelled or every entry is rate limited) the run stays `needs_input` and
    request.md is not touched, so the same answer can simply be given again (audit M11)."""
    stored = load_plan(run_dir)
    meta = load_meta(run_dir)
    if stored is None or not stored.needs_input:
        raise ServiceError("this run's plan is not waiting for an answer.", 2)
    request = (run_dir / "request.md").read_text(encoding="utf-8").strip()
    clarified = f"{request}\n\n## Clarification\nQuestion: {stored.question}\nAnswer: {text}"
    raw = run_dir / "planner_raw.json"
    if raw.exists():  # keep every attempt
        n = 1
        while (run_dir / f"planner_raw.{n}.json").exists():
            n += 1
        raw.rename(run_dir / f"planner_raw.{n}.json")
    outcome = _make_plan(clarified, target, cfg, get_adapter, run_dir=run_dir, cancel=cancel, db_path=db_path, activity=activity)
    models = meta.get("models") or planned_models(outcome, cfg, ["planner"])
    new_meta = save_outcome(run_dir, outcome, models, status_without_plan="needs_input")
    new_meta["total_tokens"] += int(meta.get("total_tokens", 0))
    old_roles = meta.get("plan_role_tokens") or {"planner": int(meta.get("total_tokens", 0))}
    new_meta["plan_role_tokens"] = {
        r: new_meta["plan_role_tokens"].get(r, 0) + old_roles.get(r, 0) for r in {*new_meta["plan_role_tokens"], *old_roles}
    }
    write_meta(run_dir, new_meta)
    if outcome.plan is None:
        return PlanResult(run_dir, outcome, new_meta, next_actions(new_meta, run_dir, target.name))
    atomic_write(run_dir / "request.md", clarified + "\n")
    return PlanResult(run_dir, outcome, new_meta, _plan_next(outcome, new_meta, run_dir, target.name))


# ---------- one-shot calls, the sandbox by hand, and the small questions the commands ask ----------

def ask(agent: str, prompt: str, *, model: str | None, cwd: Path, db_path: Path | None, get_adapter: Callable[[str], AgentAdapter],
        cancel: threading.Event | None = None, on_event: Callable[[AgentStreamEvent], None] | None = None) -> AgentResult:  # fmt: skip
    """One call to one CLI, logged in the usage database. Returns the result; a failed call is `result.ok` False, not an exception.
    No raw stream is saved: there is no run folder to put it in."""
    request = AgentRequest(prompt=prompt, cwd=Path(cwd).resolve(), model=model, cancel=cancel, on_event=on_event)
    return budget.run_agent(get_adapter(agent), request, db_path)


def sandbox_test(target: ResolvedRepo, cfg: Config, *, src: Path | None = None, retest: bool = False, timeout_s: int = 600,
                 probe: bool = False, log: Callable[[str], None] = lambda m: None, cancel: threading.Event | None = None):  # fmt: skip
    """The repo's tests in the sandbox by hand (no model call, no run folder). A refusal is a ServiceError with code 2."""
    try:
        return sandbox_manual.run_manual(target, cfg.sandbox, src=src, retest=retest, timeout_s=timeout_s, probe=probe, log=log,
                                         cancel=cancel)  # fmt: skip
    except sandbox_manual.ManualError as e:
        raise ServiceError(str(e), 2) from e


def answer_target(meta: dict, step: str | None) -> str:
    """What an answer goes to: `plan` (the planner asked and no step exists yet) or `step` (re-run a step that asked)."""
    if not meta.get("steps") and step is None and meta.get("status") == "needs_input":
        return "plan"
    return "step"


WAITING_FOR_YOU = ("awaiting_approval", "needs_input")


def waiting_step(meta: dict, statuses: tuple[str, ...] = WAITING_FOR_YOU) -> str:
    """The id of the one step that is waiting for you, or a ServiceError that says what to do."""
    waiting = [sid for sid, st in (meta.get("steps") or {}).items() if st.get("status") in statuses]
    if len(waiting) == 1:
        return waiting[0]
    if not waiting:
        raise ServiceError("no step is waiting for you.", 2)
    raise ServiceError(f"more than one step is waiting ({', '.join(waiting)}); name one, e.g. --step {waiting[0]}.", 2)


RUN_ROLES = ("planner", "builder", "reviewer")  # the roles a run calls, in the order it calls them
RUN_TOKENS_LOW, RUN_TOKENS_HIGH = 150_000, 300_000  # a rough guide for a small task, shown before a run is started


@dataclass(frozen=True)
class RunPreview:
    roles: tuple[tuple[str, str], ...]  # (role, the model it will use first)
    tokens_low: int
    tokens_high: int


def run_preview(cfg: Config) -> RunPreview:
    """Who will do what, and roughly how much plan quota it uses, so a run is never started blind."""
    roles = tuple((r, cfg.roles[r][0].label) for r in RUN_ROLES if cfg.roles.get(r))
    review_off = getattr(cfg, "review", "on") == "off"
    return RunPreview(tuple(x for x in roles if not (review_off and x[0] == "reviewer")), RUN_TOKENS_LOW, RUN_TOKENS_HIGH)
