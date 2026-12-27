"""Execute a stored plan: build -> post-checks -> tests -> review -> commit, with bounded repair rounds.

Step states: pending | running | done | failed | needs_input | awaiting_approval | rejected.
Run statuses add `cancelled`: `cancel()` (any thread) or a second Ctrl-C (`stop_now()`) kills the running agent or test
process, writes the step back as `pending` (error "cancelled") with its `resume_phase`, and `resume` continues.
While a step runs, `phase` is one of build | checks | tests | review | need_repair | repair | commit.
A step that stops or pauses mid-way stores `stage` (why it stopped) and `resume_phase` (where to continue),
so `resume`, `approve` and `answer` can pick it up without redoing finished work.
meta.json is rewritten after every transition so a crash or a usage limit can be resumed.
"""

from __future__ import annotations

import functools
import json
import shlex
import shutil
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from pydantic import ValidationError

from . import workspace
from .adapters.base import AgentAdapter, AgentRequest, AgentResult, ErrorKind, failure
from .adapters.claude_code import CONFINE_ARGS
from .adapters.process import child_env, run_process
from . import review as review_mod
from . import runlock
from . import sandbox
from . import shim
from . import warm
from .build import BuildReport, load_schema_file
from .checks import classify, is_self_hosting_repo, outside_plan
from .config import Config, Entry, ResolvedRepo
from .events import (
    AgentActivity, AgentCalled, AgentFinished, CallActivity, Meta, PhaseChanged, RunCrashed, RunEvent, RunFinished,
    RunStarted, StepFinished, StepStarted, Stopped, freeze,
)
from .gitproc import GitStopped
from .plan import Plan, Step
from .planner import extract_json
from .router import call_role
from .sandbox import OFF_WARNING
from .runs import load_meta, load_plan, write_meta
from .streamfiles import stream_path

ROLES_DIR = Path(__file__).parent / "roles"
BUILDER_TIMEOUT_S = 20 * 60
REPAIR_TIMEOUT_S = 20 * 60
REVIEW_TIMEOUT_S = 10 * 60
TAIL_LINES = 150
TEST_TIMEOUT_S = 10 * 60
BUILDER_TOOLS = "Read,Grep,Glob,Edit,Write,Bash"
DENIED_BASH = ("Bash(git)", "Bash(git *)", "Bash(uv add*)", "Bash(uv pip*)", "Bash(pip *)", "Bash(rm *)", "Bash(del *)")

AdapterFactory = Callable[[str], AgentAdapter]

# A step found `running` after a crash continues at its stored phase when repeating that phase is safe. `build` and
# `repair` are not: a killed agent leaves partial edits, so they reset the worktree and rebuild from zero.
RESUMABLE_PHASES = ("checks", "tests", "review", "need_repair", "commit")
# State of one build attempt. A rebuild clears it (cost counters, answers and risk approval are kept).
ATTEMPT_FIELDS = (
    "rounds", "rounds_used", "rounds_total", "repair_ctx", "reviews", "last_failure", "session_id", "session_entry",
    "approved", "tests", "changed_files", "flagged", "flagged_items", "hidden_files", "summary", "commit_intent",
)  # fmt: skip


def resume_point(phase: str | None) -> str | None:
    """Phase to continue at for a step that was `running` when the process died; None means rebuild from zero."""
    return phase if phase in RESUMABLE_PHASES else None


class ExecError(RuntimeError):
    """A precondition failed; nothing was run."""


# The test environment check before an agent call may have to prepare the venv volume (network, once per dependency change).
PREWARM_TIMEOUT_S = 15 * 60


class _ShimCall:
    """One agent call's shim: the handle while it runs, and what was found out after it."""

    def __init__(self, handle: shim.ShimHandle) -> None:
        self.handle = handle
        self.problem: str | None = None  # the shim files were changed or removed
        self.calls: list[shim.Call] = []  # what the runner recorded


@dataclass
class ExecOutcome:
    status: str  # done | paused | cancelled | failed | needs_input | awaiting_approval | rejected
    step_id: str | None = None
    message: str = ""


# ---------- pure helpers ----------


def builder_instructions() -> str:
    return (ROLES_DIR / "builder.md").read_text(encoding="utf-8")


def repair_instructions() -> str:
    return (ROLES_DIR / "repair.md").read_text(encoding="utf-8")


def reviewer_instructions() -> str:
    return (ROLES_DIR / "reviewer.md").read_text(encoding="utf-8")


def repair_args(
    test_command: str, retest_command: str | None, role_text: str, input_dir: Path, *, sandboxed: bool = False
) -> list[str]:
    """Same permissions as the Builder, plus read access to ONE folder of per-round inputs (never the step folder).
    Sandboxed: the one Bash command is `orch-test` and there is no retest (the sandbox skips it)."""
    extra = (retest_command,) if retest_command and not sandboxed else ()
    return builder_args(test_command, role_text, extra, sandboxed=sandboxed) + ["--add-dir", str(input_dir)]


def reviewer_args(agent: str, role_text: str, step_dir: Path) -> tuple[list[str], str | None]:
    """(extra CLI args, role text to put inline in the prompt). Read-only either way."""
    if agent == "claude":
        return [
            *CONFINE_ARGS,
            "--permission-prompts", "none",
            "--tools", "Read,Grep,Glob",
            "--add-dir", str(step_dir),
            "--append-system-prompt", role_text,
        ], None  # fmt: skip
    return ["--mode", "plan", "--sandbox", "--add-dir", str(step_dir)], role_text


def builder_args(
    test_command: str, role_text: str, extra_commands: tuple[str, ...] = (), *, sandboxed: bool = False
) -> list[str]:
    """Exact tool permissions for the Builder. Commands MUST come from config.yaml, never from the plan.
    Sandboxed (a `sandbox: docker` repo): the one Bash command is the `orch-test` shim, which runs the same tests in the
    container; the host never executes anything the agent wrote."""
    allowed = ["Read", "Grep", "Glob", "Edit", "Write"]
    commands = [shim.SHIM_NAME] if sandboxed else [test_command, *extra_commands]
    for c in dict.fromkeys(commands):
        allowed.append(f"Bash({c})")  # exact match only: a trailing `*` lets pytest flags (--basetemp, -p) through
    return [
        *CONFINE_ARGS,
        "--permission-prompts", "none",
        "--tools", BUILDER_TOOLS,
        "--allowedTools", ",".join(allowed),
        "--disallowedTools", ",".join(DENIED_BASH),
        "--append-system-prompt", role_text,
    ]  # fmt: skip


def build_prompt(
    plan: Plan, step: Step, done_titles: list[str], test_command: str, answers: list[str] | None = None, *,
    sandboxed: bool = False,
) -> str:  # fmt: skip
    lines = ["## Goal", plan.goal, ""]
    if plan.assumptions:
        lines += ["## Assumptions", *[f"- {a}" for a in plan.assumptions], ""]
    lines += [
        f"## Your step: [{step.id}] {step.title}",
        step.description,
        "",
        "Files expected: " + (", ".join(step.files) or "none listed"),
        f"Acceptance: {step.acceptance}",
        "",
        "## Already done (earlier steps, committed)",
        *([f"- {t}" for t in done_titles] or ["- (none)"]),
        "",
    ]
    if answers:
        lines += ["## Answers from the human to your earlier question", *[f"- {a}" for a in answers], ""]
    lines += [
        "## Test command",
        f"Run this before you finish: {test_command}",
        *([SANDBOX_NOTE, ""] if sandboxed else []),
        "",
        "Do only this step. Reply with the JSON report only.",
    ]
    return "\n".join(lines)


SANDBOX_NOTE = (
    "`orch-test` runs the project's tests in a sandbox: a Linux container with no network and nothing outside a copy of "
    "your working directory. It takes no arguments. Its output and exit code are pytest's own. If it prints a line "
    "starting `ORCH SANDBOX ERROR`, the sandbox itself failed; that is not a test failure and no code change fixes it. "
    "Stop, set `blocked` to true and put that line in `question`."
)

HIDDEN_NOTE_REVIEW = (
    "## Files added by the orchestrator on purpose\n"
    "{files} were added by the orchestrator on purpose (extra tests the builder did not see). Do not flag them as "
    "scope creep or an unrequested file. Do review whether the code makes them pass."
)
HIDDEN_NOTE_REPAIR = (
    "## Files added by the orchestrator on purpose\n"
    "{files} were added by the orchestrator on purpose. Never delete, rename or edit them; change the code so "
    "they pass."
)

RESUME_HEADER = (
    "You are now in REPAIR mode for the step you just worked on. Fix only what is described below, with the "
    "smallest change. Never weaken, skip or delete tests. No git, no dependency changes, stay in the working "
    "directory. Reply with the JSON report only.\n\n"
)


def repair_prompt(
    plan: Plan, step: Step, ctx: dict, test_tail: str, input_dir: Path, test_command: str,
    retest_command: str | None, answers: list[str] | None = None, hidden_files: list[str] | None = None,
    *, sandboxed: bool = False,
) -> str:  # fmt: skip
    reasons = []
    if "tests" in ctx["reasons"]:
        reasons.append("the tests fail")
    if "review" in ctx["reasons"]:
        reasons.append("the reviewer rejected the change")
    lines = [
        "## Goal", plan.goal, "",
        f"## Step to repair: [{step.id}] {step.title}", step.description, "",
        f"Acceptance: {step.acceptance}", "",
        "## Why this repair round: " + " and ".join(reasons), "",
    ]  # fmt: skip
    if "tests" in ctx["reasons"]:
        lines += [f"## Test output (last {TAIL_LINES} lines)", "```", test_tail.rstrip(), "```", ""]
    if ctx["issues"]:
        lines += ["## Reviewer issues to fix (blocker/major)"]
        for i in ctx["issues"]:
            loc = f"{i['file']}:{i['line']}" if i.get("line") else i["file"]
            lines.append(f"- [{i['severity']}] {loc}: {i['problem']} -> fix: {i['fix']}")
        lines.append("")
    if answers:
        lines += ["## Answers from the human to your earlier question", *[f"- {a}" for a in answers], ""]
    if hidden_files:
        lines += [HIDDEN_NOTE_REPAIR.format(files=", ".join(hidden_files)), ""]
    lines += [
        f"## Files for this round (read-only folder): {input_dir}",
        "- diff.patch (the current uncommitted change of this step), test_tail.txt, review_issues.json",
        "",
        "## Test commands",
        *([f"Quick re-test first: {retest_command}"] if retest_command and not sandboxed else []),
        f"Full test command (must pass): {test_command}",
        *([SANDBOX_NOTE] if sandboxed else []),
        "",
        "Fix this step only. Reply with the JSON report only.",
    ]  # fmt: skip
    return "\n".join(lines)


def review_prompt(
    plan: Plan, step: Step, diff_path: Path, test_command: str, inline_role: str | None = None,
    hidden_files: list[str] | None = None,
) -> str:  # fmt: skip
    lines = [inline_role, ""] if inline_role else []
    lines += [
        "## Goal", plan.goal, "",
        f"## Step under review: [{step.id}] {step.title}", step.description, "",
        "Files expected: " + (", ".join(step.files) or "none listed"),
        f"Acceptance: {step.acceptance}", "",
        "## The change",
        f"Read this file first: {diff_path}",
        "It is the unified diff of this step's uncommitted change in the current working directory (new files included).",
        f"The orchestrator already ran `{test_command}` and it passed.", "",
    ]  # fmt: skip
    if hidden_files:
        lines += [HIDDEN_NOTE_REVIEW.format(files=", ".join(hidden_files)), ""]
    lines += ["Reply with the JSON review only."]
    return "\n".join(lines)


def tail_lines(path: Path, n: int) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]) + "\n"
    except OSError:
        return ""


def _parse_json(result: AgentResult, model):
    """Validate the reply against a pydantic model. Returns (obj | None, error strings)."""
    data: object = result.structured
    if data is None:
        try:
            data = extract_json(result.text)
        except (json.JSONDecodeError, ValueError):
            return None, ["the reply was not valid JSON"]
    try:
        return model.model_validate(data), []
    except ValidationError as e:
        return None, [x["msg"] for x in e.errors()]


def _parse_report(result: AgentResult) -> BuildReport | None:
    return _parse_json(result, BuildReport)[0]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_step_state(title: str) -> dict:
    return {
        "title": title, "status": "pending", "tokens": 0, "calls": 0, "tests": None, "commit": None,
        "warnings": [], "question": None, "error": None, "stage": None, "rule": None, "phase": None,
        "resume_phase": None, "roles_tokens": {}, "rounds_used": 0, "rounds_total": 0, "rounds": [],
        "reviews": [], "approved": [], "answers": [], "repair_ctx": None, "last_failure": None,
        "risk_approved": False, "base_sha": None,
    }  # fmt: skip


def _inside(path: Path, parent: Path) -> bool:
    p, q = path.resolve(), parent.resolve()
    return p == q or q in p.parents


def check_hidden_tests(hidden: Path, repo: Path, worktree: Path | None = None) -> list[str]:
    """Validate --hidden-tests DIR and return the file names to copy. Raises ExecError (nothing is spent yet).

    Refused: not a directory, empty, subfolders, DIR inside the target repo or inside any orch worktree (the
    builder could read it), or a name that already exists in the repo's tests/ (at HEAD) or in the worktree's tests/."""
    hidden = Path(hidden)
    if not hidden.is_dir():
        raise ExecError(f"--hidden-tests {hidden} is not a directory")
    if _inside(hidden, repo):
        raise ExecError(f"--hidden-tests {hidden} is inside the target repo {repo}; keep it outside so the builder cannot see it")
    roots = [workspace.worktree_root()] + ([worktree] if worktree else [])
    if any(_inside(hidden, r) for r in roots):
        raise ExecError(f"--hidden-tests {hidden} is inside an orch worktree; keep it outside")
    entries = sorted(hidden.iterdir())
    if any(e.is_dir() for e in entries):
        raise ExecError(f"--hidden-tests {hidden} has subfolders; only flat files are copied")
    names = [e.name for e in entries if e.is_file() and not e.name.startswith(".")]  # dotfiles (markers) are skipped
    if not names:
        raise ExecError(f"--hidden-tests {hidden} has no files")
    tracked = set(workspace.git(Path(repo), "ls-tree", "-r", "--name-only", "HEAD", "--", "tests/", check=False).stdout.split())
    clash = [n for n in names if f"tests/{n}" in tracked or (Path(repo) / "tests" / n).exists()]
    if worktree is not None:
        clash += [n for n in names if (worktree / "tests" / n).exists() and n not in clash]
    if clash:
        raise ExecError("--hidden-tests: tests/ already has file(s) named " + ", ".join(clash))
    return names


def _exclusive(fn):
    """Hold the run's lock for the whole public call, so two executors never work on one run."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        try:
            self._lock = runlock.acquire(self.run_dir)
        except runlock.RunLocked as e:
            raise ExecError(f"run {self.run_dir.name} is being executed by {e.info.describe()}; stop it first") from None
        self._thread_id = threading.get_ident()
        self._action, self._run_started = fn.__name__, False
        try:
            try:
                outcome = fn(self, *args, **kwargs)
            except KeyboardInterrupt as e:  # Ctrl-C (second press) or a raw interrupt: leave a consistent, resumable step
                if isinstance(e, GitStopped):
                    self.log(str(e))
                outcome = self._interrupted()
                if outcome is None:
                    raise
            except BaseException as e:
                if self._run_started:  # got past its preconditions: the stream must still end with a terminal event
                    self._emit_crashed(e)
                raise
            self._emit_terminal(outcome)
            return outcome
        finally:
            self._lock.release()
            self._lock = None

    return wrapper


# ---------- executor ----------


class Executor:
    def __init__(
        self,
        repo: ResolvedRepo,
        run_dir: Path,
        cfg: Config,
        get_adapter: AdapterFactory,
        log: Callable[[str], None] = lambda m: None,
        on_update: Callable[[dict], None] | None = None,
        hidden_tests: Path | None = None,
        cancel: threading.Event | None = None,
        on_event: Callable[[RunEvent], None] | None = None,
        db_path: Path | None = None,
        notice: Callable[[str], None] | None = None,
    ):
        self.db_path = db_path  # the usage DB for this run's calls; None = the default
        self.repo, self.run_dir, self.cfg, self.get_adapter, self.log = repo, run_dir, cfg, get_adapter, log
        # Deprecated: hands out the live, mutable meta dict (audit D3). Use `on_event`; removed after the shell lands.
        self.on_update = on_update
        # Typed events with frozen snapshots. Called on the executor thread and must not block: a UI thread should pass
        # `EventBuffer.emit`. A consumer that raises never fails the run (one warning is logged).
        self.on_event = on_event
        # Where a notice from an agent's stream goes (an unusual rate limit status, a raw file that could not be written).
        # The shell passes one that keeps it out of the transcript.
        self.notice = notice or log
        self._calls = 0  # agent calls so far: groups the activity of one call
        self._snapshot: Meta | None = None  # the meta as last saved, frozen once for all the activity that follows
        self._seq = 0
        self._action = ""
        self._run_started = False
        self._consumer_warned = False
        self.hidden_tests = Path(hidden_tests).resolve() if hidden_tests else None
        self.meta: dict = {}
        self.plan: Plan | None = None
        self.test_command = ""
        self.retest_command: str | None = None
        self.wt: Path = Path()
        self.last_entry: Entry | None = None  # entry that served the most recent agent call
        self._resume_after: datetime | None = None
        self._lock: runlock.RunLock | None = None
        self._cancel = cancel if cancel is not None else threading.Event()
        self._thread_id: int | None = None  # the thread running the public call (where a signal handler may raise)
        self._critical_depth = 0
        self._stop_pending = False  # a stop-now arrived inside a critical section; it is raised when the section ends
        self._interrupting = False
        self._crash_commit_sid: str | None = None  # a step found `running` at phase commit: its commit may already exist
        self.last_called = False  # False when the last _agent() found every entry cooling and called nothing
        self._retest_skipped: set[str] = set()  # steps whose skipped retest was already logged

    # -- cancel --
    def cancel(self) -> None:
        """Ask the run to stop. Safe from any thread: only sets the event. The thread running the executor kills the
        child process within one poll and writes the step back as `pending` (error "cancelled")."""
        self._cancel.set()

    def stop_now(self) -> None:
        """Second Ctrl-C: cancel, and when called on the executor's own thread (a signal handler) interrupt right away.
        Inside a critical section (the meta save, the commit) the interrupt waits until the section has finished."""
        self._cancel.set()
        if self._interrupting or threading.get_ident() != self._thread_id:
            return  # already stopping, or another thread: the cancel event is all that can be done
        if self._critical_depth:
            self._stop_pending = True
            return
        raise KeyboardInterrupt

    @contextmanager
    def _critical(self):
        """A short section that must not be cut in two by `stop_now()` (meta save, commit, cost bookkeeping)."""
        self._critical_depth += 1
        try:
            yield
        finally:
            self._critical_depth -= 1
        if self._critical_depth == 0 and self._stop_pending and not self._interrupting:
            self._stop_pending = False
            raise KeyboardInterrupt

    def _cancelled(self, sid: str, resume_phase: str | None) -> ExecOutcome:
        """Write the step back so `resume` continues it, and stop the run as `cancelled`."""
        self._set_step(sid, status="pending", error="cancelled", resume_phase=resume_phase)
        how = f"continues at {resume_phase}" if resume_phase else "rebuilds the step"
        return self._stop("cancelled", sid, f"stopped by you; `orch resume` {how}")

    def _interrupted(self) -> ExecOutcome | None:
        """A KeyboardInterrupt reached the public call. Save the running step as cancelled (None: nothing to save)."""
        if not self.meta.get("steps"):
            return None
        self._interrupting = True
        self._cancel.set()
        running = next((sid for sid, s in self.meta["steps"].items() if s.get("status") == "running"), None)
        if running is None:
            return self._stop("cancelled", None, "stopped by you; `orch resume` continues with the next step")  # type: ignore[arg-type]
        return self._cancelled(running, resume_point(self._st(running).get("phase")))

    # -- meta --
    def _save(self) -> None:
        with self._critical():
            write_meta(self.run_dir, self.meta)
            self._snapshot = None
            if self._lock is not None:
                self._lock.beat()
            if self.on_update is not None:
                self.on_update(self.meta)

    def _emit(self, cls: type[RunEvent], _meta: Mapping | None = None, **kw) -> None:
        """Build an event from the current meta (frozen) and hand it to `on_event`. Nothing is built without a consumer."""
        if self.on_event is None:
            return
        self._send(cls, lambda: freeze(self.meta if _meta is None else _meta), **kw)

    def _send(self, cls: type[RunEvent], meta: Callable[[], Meta], **kw) -> None:
        try:
            self._seq += 1
            self.on_event(cls(seq=self._seq, run_id=self.run_dir.name, meta=meta(), **kw))
        except Exception as e:  # a UI bug must not fail a run, but it must not be silent either
            if not self._consumer_warned:
                self._consumer_warned = True
                self.log(f"event consumer failed: {e}")

    def _emit_terminal(self, o: ExecOutcome) -> None:
        if o.status == "done":
            self._emit(RunFinished, message=o.message)
        else:
            self._emit(Stopped, outcome=o.status, step_id=o.step_id, message=o.message)

    def _emit_crashed(self, e: BaseException) -> None:
        try:
            saved: Mapping | None = load_meta(self.run_dir)  # the last SAVED state, not unsaved in-memory edits
        except Exception:
            saved = None
        self._emit(RunCrashed, _meta=saved, error=f"{type(e).__name__}: {e}")

    def _set_step(self, sid: str, **kw) -> dict:
        s = self.meta["steps"][sid]
        prev, new = s.get("status"), kw.get("status")
        prev_phase = s.get("phase")
        if new is not None and new != prev:  # timestamps are data only: the latest running segment of the step
            if new == "running":
                s["started_at"] = _utc_now()
                s.pop("ended_at", None)
            elif prev == "running":
                s["ended_at"] = _utc_now()
        s.update(kw)
        self._save()
        if new == "running":  # also when a crashed step is found `running` and continues: it is a new attempt segment
            self._emit(StepStarted, step_id=sid, title=s.get("title", ""), phase=s.get("phase"))
        elif kw.get("phase") is not None and kw["phase"] != prev_phase:
            self._emit(PhaseChanged, step_id=sid, phase=kw["phase"])
        return s

    def _mark_run_start(self) -> None:
        self.meta.setdefault("started_at", _utc_now())
        self.meta.pop("ended_at", None)
        self.meta["sandbox"] = self.repo.sandbox  # shown in every header; refreshed on resume, approve and answer
        if self.repo.sandbox == "off":
            self.log("warning: " + OFF_WARNING)

    def _mark_run_end(self) -> None:
        self.meta["ended_at"] = _utc_now()

    def _stop(self, run_status: str, sid: str, message: str) -> ExecOutcome:
        self.meta["status"] = run_status
        self._mark_run_end()
        self._save()
        return ExecOutcome(run_status, sid, message)

    def _st(self, sid: str) -> dict:
        """Step state with every Phase 4 field present (older meta.json files lack them)."""
        s = self.meta["steps"][sid]
        for k, v in new_step_state(s.get("title", "")).items():
            s.setdefault(k, v)
        return s

    # -- setup --
    def _load(self) -> None:
        if not self.repo.test_command:
            raise ExecError(
                "this repo has no test_command in config.yaml; add it under repos: (the plan's test_command is never used)"
            )
        self.test_command = self.repo.test_command
        self.retest_command = self.repo.retest_command or None
        self.plan = load_plan(self.run_dir)
        if self.plan is None:
            raise ExecError("this run has no stored plan (planning failed)")
        if self.plan.needs_input:
            raise ExecError(f"the plan needs input first: {self.plan.question}")
        self.meta = load_meta(self.run_dir)
        for role in ("builder", "repair"):
            if any(e.agent != "claude" for e in self.cfg.roles[role]):
                raise ExecError(f"the {role} role must use agent 'claude' (agy has no tool allow-list)")

    def _load_started(self, need_worktree: bool = True) -> None:
        self._load()
        ex = self.meta.get("exec")
        if not ex or "steps" not in self.meta:
            raise ExecError("this run was never started; use `orch exec`")
        if self.meta.get("status") == "rejected":
            raise ExecError("this run was rejected; start a new run")
        self.wt = Path(ex["worktree"])
        if self.hidden_tests is None and ex.get("hidden_tests"):
            self.hidden_tests = Path(ex["hidden_tests"]["dir"])
        if need_worktree and not self.wt.is_dir():
            raise ExecError(f"the worktree {self.wt} is gone (orch clean?); it cannot be continued")

    @_exclusive
    def start(self) -> ExecOutcome:
        self._load()
        assert self.plan is not None
        if "exec" in self.meta:
            raise ExecError("this run was already started; use `orch resume`")
        run_id = self.run_dir.name
        warnings: list[str] = []
        if self.plan.test_command.strip() != self.test_command.strip():
            w = (
                f"plan test_command {self.plan.test_command!r} differs from config {self.test_command!r}; "
                "using config"
            )
            warnings.append(w)
            self.log("warning: " + w)
        if self.hidden_tests is not None:  # refuse before a worktree exists
            check_hidden_tests(self.hidden_tests, self.repo.path)
        wt = workspace.create(self.repo.path, self.repo.name or self.repo.path.name, run_id)
        self.wt = wt.path
        self.meta["exec"] = {
            "worktree": str(wt.path),
            "branch": wt.branch,
            "base_sha": wt.base_sha,
            "repo_name": self.repo.name or self.repo.path.name,
            "test_command": self.test_command,
            "retest_command": self.retest_command,
            "warnings": warnings,
        }
        if self.hidden_tests is not None:
            self.meta["exec"]["hidden_tests"] = {"dir": str(self.hidden_tests), "step": None, "files": []}
        self.meta["steps"] = {s.id: new_step_state(s.title) for s in self.plan.topo_order()}
        self.meta["status"] = "executing"
        self._mark_run_start()
        self._save()
        return self._loop()

    @_exclusive
    def resume(self) -> ExecOutcome:
        self._load_started()
        if self.meta.get("status") == "done":
            return ExecOutcome("done", None, "already done")
        self.meta["status"] = "executing"
        self.meta.pop("resume_after", None)
        self._mark_run_start()
        self._save()
        return self._loop()

    # -- human decisions --
    def _pick(self, step_id: str | None, statuses: tuple[str, ...], what: str) -> str:
        steps = self.meta["steps"]
        if step_id is not None:
            if step_id not in steps:
                raise ExecError(f"no step {step_id!r} in this run")
            if steps[step_id]["status"] not in statuses:
                raise ExecError(f"step {step_id} is {steps[step_id]['status']}, not {what}")
            return step_id
        found = [sid for sid, s in steps.items() if s["status"] in statuses]
        if len(found) != 1:
            raise ExecError(f"{len(found)} steps are {what}; name one with --step" if found else f"no step is {what}")
        return found[0]

    @_exclusive
    def approve(self, step_id: str | None = None, retry: bool = False) -> ExecOutcome:
        self._load_started()
        sid = self._pick(step_id, ("awaiting_approval",), "awaiting approval")
        st = self._st(sid)
        stage = st.get("stage")
        if stage == "repairs_exhausted":
            if not retry:
                raise ExecError(
                    f"step {sid} still fails after {st['rounds_used']} repair round(s); orch never commits failing "
                    f"tests or a rejected change. Use --retry for another set of repair rounds."
                )
            self._set_step(sid, status="pending", resume_phase="need_repair", rounds_used=0, stage=None, rule=None,
                           error=None)  # fmt: skip
        elif stage == "post_check":
            approved = st["approved"] + [a for a in st.get("flagged_items") or [] if a not in st["approved"]]
            self._set_step(sid, status="pending", resume_phase="tests", approved=approved, stage=None, rule=None,
                           flagged=None, flagged_items=None)  # fmt: skip
        elif stage == "pre_builder":
            self._set_step(sid, status="pending", risk_approved=True, resume_phase=None, stage=None, rule=None)
        else:
            raise ExecError(f"step {sid} has no recorded stop reason; it cannot be approved")
        self.meta["status"] = "executing"
        self._mark_run_start()
        self._save()
        return self._loop()

    @_exclusive
    def reject(self, step_id: str) -> ExecOutcome:
        self._load_started(need_worktree=False)
        sid = self._pick(step_id, ("awaiting_approval", "needs_input", "failed", "pending", "running"), "open")
        self._set_step(sid, status="rejected", resume_phase=None)
        return self._stop("rejected", sid, f"step {sid} rejected by you; the run is stopped")

    @_exclusive
    def answer(self, step_id: str | None, text: str) -> ExecOutcome:
        self._load_started()
        sid = self._pick(step_id, ("needs_input",), "waiting for an answer")
        st = self._st(sid)
        answers = st["answers"] + [text]
        phase = "need_repair" if st.get("stage") == "repair" else None
        self._set_step(sid, status="pending", answers=answers, resume_phase=phase, question=None, stage=None)
        self.meta["status"] = "executing"
        self._mark_run_start()
        self._save()
        return self._loop()

    # -- main loop --
    def _loop(self) -> ExecOutcome:
        assert self.plan is not None
        steps = self.meta["steps"]
        self._run_started = True  # past the preconditions: from here every exit ends with one terminal event
        self._emit(RunStarted, action=self._action)
        self._sweep_orphans()
        for step in self.plan.topo_order():
            st = self._st(step.id)
            if st["status"] == "done":
                continue
            if st["status"] in ("failed", "needs_input", "awaiting_approval", "rejected"):
                return self._stop(st["status"], step.id, f"step {step.id} is {st['status']}")
            if any(steps[d]["status"] != "done" for d in step.depends_on):
                return self._stop("failed", step.id, f"step {step.id} depends on an unfinished step")
            if self._cancel.is_set():
                return self._stop("cancelled", step.id, f"stopped by you before step {step.id}; `orch resume` continues it")
            phase = st.get("resume_phase")
            if phase is None and st["status"] == "running":  # the process died mid-step
                phase = resume_point(st.get("phase"))
            if phase == "commit":  # the commit may already exist (died, or was stopped, right after `git commit`)
                self._crash_commit_sid = step.id
            if step.risk_flags and not st["risk_approved"] and phase is None:
                self._set_step(step.id, status="awaiting_approval", stage="pre_builder", rule=", ".join(step.risk_flags))
                return self._stop("awaiting_approval", step.id, f"step {step.id} has risk flags: {', '.join(step.risk_flags)}")
            outcome = self._run_step(step, phase)
            if outcome is not None:
                return outcome
        self.meta["status"] = "done"
        self._mark_run_end()
        self._save()
        return ExecOutcome("done", None, "all steps done")

    def _sweep_orphans(self) -> None:
        """Containers of this run's label that an earlier orch process left behind (it was killed hard). The run lock
        guarantees no live process owns this run id, so every container with the label is a leftover. Never fails the run."""
        if self.repo.sandbox != "docker":
            return
        try:
            gone = sandbox.sweep(self.run_dir.name, self.log)
        except sandbox.SandboxError as e:  # a run id docker cannot take as a label value; run_tests will report it
            self.log(f"warning: no orphan sweep: {e}")
            return
        if gone:
            self.log(f"removed {len(gone)} sandbox container(s) left over from an earlier process of this run")

    def _warn(self, sid: str, msg: str) -> None:
        s = self._st(sid)
        if msg in s["warnings"]:
            return
        self.log(f"warning [{sid}]: {msg}")
        s["warnings"].append(msg)
        self._save()

    # -- agent calls --
    def _saved_snapshot(self) -> Meta:
        if self._snapshot is None:
            self._snapshot = freeze(self.meta)
        return self._snapshot

    def _call_activity(self, sid: str, role_name: str) -> CallActivity:
        """The `on_event` of one call: its tool calls become AgentActivity events, its notices go to `self.notice`."""
        self._calls += 1
        call_id = self._calls

        def report(tool: str, target: str, quiet: bool, more: int) -> None:
            self._send(AgentActivity, self._saved_snapshot, step_id=sid, role=role_name, call_id=call_id,
                       tool=tool, target=target, quiet=quiet, more=more)  # fmt: skip

        return CallActivity(report if self.on_event is not None else None, lambda text: self.notice(f"[{sid}] {text}"))

    def _agent(self, sid: str, role_name: str, build: Callable[[Entry], AgentRequest]) -> AgentResult:
        """Run one role call through the router. If every usable entry is rate limited (or cooling) the returned
        result is a RATE_LIMITED failure and `self._resume_after` says when to try again."""
        if self._cancel.is_set():  # nothing is called, nothing is logged
            self.last_entry, self.last_called = None, False
            return failure(self.cfg.roles[role_name][0].agent, ErrorKind.CANCELLED, "cancelled before the call")
        folder = self.run_dir / "steps" / sid
        folder.mkdir(parents=True, exist_ok=True)
        activity, raw_stream = self._call_activity(sid, role_name), stream_path(folder, role_name)

        def with_env(entry: Entry) -> AgentRequest:
            return build(entry).model_copy(update={"env_passthrough": list(self.repo.env_passthrough),
                                                   "on_event": activity, "raw_stream_path": raw_stream})  # fmt: skip

        routed = call_role(role_name, with_env, self.get_adapter, self.cfg, cancel=self._cancel, db_path=self.db_path)
        activity.flush()  # before AgentFinished, so a burst's "+N more" belongs to this call
        self._resume_after = routed.resume_after if routed.paused else None
        if routed.paused and routed.rate_limited is None:  # nothing was called: all entries already cooling
            self.last_entry = None
            self.last_called = False
            return failure(self.cfg.roles[role_name][0].agent, ErrorKind.RATE_LIMITED, "all entries are in cooldown")
        result = routed.rate_limited if routed.paused else routed.result
        assert result is not None
        self.last_called = True
        self.last_entry = routed.entry
        with self._critical():  # tokens and counters move together
            return self._record_call(sid, role_name, routed, result)

    def _record_call(self, sid: str, role_name: str, routed, result: AgentResult) -> AgentResult:
        st = self._st(sid)
        sdir = self.run_dir / "steps" / sid
        if role_name == "builder" and not (sdir / "builder_raw.json").exists():
            raw = "builder_raw.json"
        else:
            raw = f"{role_name}_raw_{st['calls'] + 1}.json"
        (sdir / raw).write_text(json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        rt = st["roles_tokens"]
        rt[role_name] = rt.get(role_name, 0) + result.total_tokens
        upd: dict = {"tokens": st["tokens"] + result.total_tokens, "calls": st["calls"] + 1, "roles_tokens": rt}
        if routed.entry is not None:
            used = st.setdefault("roles_used", {})
            used[role_name] = {"entry": routed.entry.label, "fallback": routed.fallback}
            upd["roles_used"] = used
            self.meta.setdefault("calls_log", []).append(
                {"step": sid, "role": role_name, "entry": routed.entry.label, "fallback": routed.fallback}
            )
        if role_name in ("builder", "repair") and result.session_id and not routed.paused:
            upd["session_id"] = result.session_id
            upd["session_entry"] = routed.entry.label if routed.entry else None
        self._set_step(sid, **upd)
        self.meta["exec_tokens"] = self.meta.get("exec_tokens", 0) + result.total_tokens
        by_role = self.meta.setdefault("role_tokens", {})
        by_role[role_name] = by_role.get(role_name, 0) + result.total_tokens
        self._save()
        # A pause after rate limits made real calls but the router names no entry; the result's agent is the best label.
        self._emit(AgentCalled, step_id=sid, role=role_name,
                   entry=routed.entry.label if routed.entry is not None else result.agent, fallback=routed.fallback)  # fmt: skip
        self._emit(AgentFinished, step_id=sid, role=role_name, tokens=result.total_tokens, ok=result.ok,
                   error_kind=None if result.ok else result.error_kind.value)  # fmt: skip
        return result

    def _agent_stop(self, sid: str, role_name: str, result: AgentResult, resume_phase: str | None) -> ExecOutcome:
        if result.error_kind == ErrorKind.CANCELLED:
            return self._cancelled(sid, resume_phase)
        if result.error_kind == ErrorKind.RATE_LIMITED:
            self._set_step(sid, status="pending", error="rate limited", resume_phase=resume_phase)
            when = ""
            if self._resume_after is not None:
                self.meta["resume_after"] = self._resume_after.astimezone(timezone.utc).isoformat(timespec="seconds")
                when = " after " + self._resume_after.astimezone().strftime("%Y-%m-%d %H:%M %Z")
            return self._stop("paused", sid, f"rate limited ({role_name}); run paused, `orch resume` later{when}")
        self._set_step(sid, status="failed", error=f"{result.error_kind.value}: {result.text}"[:500], stage=role_name,
                       resume_phase=None)  # fmt: skip
        return self._stop("failed", sid, f"{role_name} failed: {result.error_kind.value}")

    # -- the orch-test shim (docker repos): the agent's one Bash command runs the tests in the container --
    @property
    def _sandboxed(self) -> bool:
        return self.repo.sandbox == "docker"

    def _shim_stop(self, sid: str, role: str, detail: str, resume_phase: str | None, *, called: bool) -> ExecOutcome:
        self._set_step(sid, status="pending", error=detail, stage="sandbox", resume_phase=resume_phase)
        tail = "" if called else f" The {role} was not called."
        return self._stop("failed", sid, f"sandbox problem for {sid}: {detail}.{tail} Fix it, then `orch resume`.")

    def _shim_begin(
        self, sid: str, role: str, resume_phase: str | None, input_dir: Path | None = None
    ) -> tuple[ExecOutcome | None, _ShimCall | None]:
        """Before a builder or repair call on a docker repo: prepare the test environment (the only network use), then write
        the shim. Returns (stop, None) when the call must not happen; (None, None) for a `sandbox: off` repo."""
        if not self._sandboxed:
            return None, None
        try:
            src = workspace._guard(self.wt, self.repo.path, self._branch)
            argv = shlex.split(self.test_command)
        except (workspace.GuardError, ValueError) as e:
            return self._shim_stop(sid, role, f"worktree or test command refused: {e}", resume_phase, called=False), None
        res = sandbox.run_tests(self.repo, self.cfg.sandbox, src, ["true"], self.run_dir.name, warm_src=self._warm_source,
                                timeout_s=PREWARM_TIMEOUT_S, cancel=self._cancel, log=self.log)  # fmt: skip
        if res.kind == "cancelled":
            return self._cancelled(sid, resume_phase), None
        if not res.passed:
            why = res.detail or f"the test environment check ended with {res.kind} (exit {res.exit_code})"
            return self._shim_stop(sid, role, f"could not prepare the test environment: {why}", resume_phase, called=False), None
        try:
            handle = shim.write_shim(self.run_dir.name, src, self.repo, self.cfg.sandbox, self._branch, argv, TEST_TIMEOUT_S)
            shim.assert_outside(handle, src, *([input_dir] if input_dir else []))
        except shim.ShimError as e:
            return self._shim_stop(sid, role, f"cannot write the orch-test shim: {e}", resume_phase, called=False), None
        return None, _ShimCall(handle)

    def _shim_end(self, sid: str, role: str, sc: _ShimCall | None) -> None:
        """After the agent call, on every way out (also a crash or Ctrl-C): remove any container the call left behind, check
        the shim files, read what the runner recorded, remove the folder."""
        if sc is None:
            return
        try:
            sandbox.sweep(self.run_dir.name, self.log)
        finally:
            sc.problem = shim.verify(sc.handle)
            sc.calls = shim.read_calls(sc.handle)
            shim.remove(sc.handle)
        self.log(f"[{sid}] {role} {shim.summary(sc.calls)}")
        for c in shim.infra_calls(sc.calls):
            self.log(f"warning [{sid}]: orch-test could not run the tests: {c.detail}")

    def _shim_tamper(self, sid: str, role: str, sc: _ShimCall | None) -> ExecOutcome | None:
        if sc is None or sc.problem is None:
            return None
        return self._shim_stop(sid, role, f"{sc.problem}; the agent's work was not used", None, called=True)

    def _shim_infra_block(self, sid: str, role: str, sc: _ShimCall | None, resume_phase: str | None) -> ExecOutcome | None:
        """The agent says it is blocked. If the runner recorded a sandbox problem (and ONLY then: the agent's words and the
        tests' output are never read for this), the question is about the sandbox, which only you can fix."""
        infra = shim.infra_calls(sc.calls) if sc is not None else []
        if not infra:
            return None
        return self._shim_stop(sid, role, f"orch-test could not run the tests: {infra[-1].detail}", resume_phase, called=True)

    # -- one step --
    def _run_step(self, step: Step, phase: str | None = None) -> ExecOutcome | None:
        """Returns an ExecOutcome to stop the run, or None to continue."""
        sid = step.id
        (self.run_dir / "steps" / sid).mkdir(parents=True, exist_ok=True)
        if phase is None:
            workspace.reset_to_head(self.wt, self._branch)  # a crashed or paused step may have left partial edits
            self._reset_attempt(sid)
            self._set_step(sid, base_sha=workspace.head_sha(self.wt))
            self._set_step(sid, status="running", error=None, question=None, warnings=[], phase="build", stage=None,
                           rule=None, resume_phase=None)  # fmt: skip
            self.log(f"[{sid}] {step.title}: running builder")
            if (stop := self._build(step)) is not None:
                return stop
            if (stop := self._copy_hidden(step)) is not None:
                return stop
            phase = "checks"
        else:
            self._set_step(sid, status="running", error=None, question=None, resume_phase=None, stage=None, rule=None)
            self.log(f"[{sid}] {step.title}: continuing at {phase}")
            if not self._st(sid).get("base_sha"):
                self._set_step(sid, base_sha=workspace.head_sha(self.wt))
        return self._pipeline(step, phase)

    def _reset_attempt(self, sid: str) -> None:
        """A step rebuilt from zero starts with a clean attempt: no rounds, reviews, session or approvals of the dead one.
        Hidden tests copied for this step are deleted by the reset, so the copy must happen again."""
        s, fresh = self._st(sid), new_step_state("")
        for k in ATTEMPT_FIELDS:
            if k in fresh:
                s[k] = fresh[k]
            else:
                s.pop(k, None)
        rec = (self.meta.get("exec") or {}).get("hidden_tests")
        if rec and rec.get("step") == sid:
            rec.update(step=None, files=[])

    def _build(self, step: Step) -> ExecOutcome | None:
        assert self.plan is not None
        sid = step.id
        steps = self.meta["steps"]
        done_titles = [steps[s.id]["title"] for s in self.plan.topo_order() if steps[s.id]["status"] == "done"]
        stop, sc = self._shim_begin(sid, "builder", None)
        if stop is not None:
            return stop
        sandboxed = sc is not None
        prompt = build_prompt(self.plan, step, done_titles, shim.SHIM_NAME if sandboxed else self.test_command,
                              self._st(sid)["answers"], sandboxed=sandboxed)  # fmt: skip
        env = shim.shim_env(sc.handle, TEST_TIMEOUT_S) if sc else {}

        def req(entry: Entry) -> AgentRequest:
            return AgentRequest(prompt=prompt, cwd=self.wt, model=entry.model, timeout_s=BUILDER_TIMEOUT_S,
                                json_schema=load_schema_file(), env_overrides=env,
                                extra_args=builder_args(self.test_command, builder_instructions(), sandboxed=sandboxed))  # fmt: skip

        try:
            result = self._agent(sid, "builder", req)
        finally:
            self._shim_end(sid, "builder", sc)
        if (stop := self._shim_tamper(sid, "builder", sc)) is not None:
            return stop
        if not result.ok:
            return self._agent_stop(sid, "builder", result, None)
        report = _parse_report(result)
        if report is None:
            self._warn(sid, "builder reply was not a valid report; relying on git and the tests")
        elif report.blocked:
            if (stop := self._shim_infra_block(sid, "builder", sc, None)) is not None:
                return stop
            self._set_step(sid, status="needs_input", question=report.question, stage="builder")
            return self._stop("needs_input", sid, f"builder is blocked: {report.question}")
        return None

    def _copy_hidden(self, step: Step) -> ExecOutcome | None:
        """--hidden-tests: after the first built step, before any check, copy DIR's files into <worktree>/tests/.
        The builder never saw them. They count as planned files and are committed with the step."""
        ex = self.meta.get("exec") or {}
        rec = ex.get("hidden_tests")
        if self.hidden_tests is None or not rec or rec.get("step"):
            return None
        sid = step.id
        try:
            names = check_hidden_tests(self.hidden_tests, self.repo.path, self.wt)
        except ExecError as e:
            self._set_step(sid, status="failed", error=str(e), stage="hidden_tests", resume_phase=None)
            return self._stop("failed", sid, str(e))
        dest = self.wt / "tests"
        dest.mkdir(parents=True, exist_ok=True)
        for n in names:
            shutil.copyfile(self.hidden_tests / n, dest / n)
        files = [f"tests/{n}" for n in names]
        rec.update(step=sid, files=files)
        self._set_step(sid, hidden_files=files)
        self.log(f"[{sid}] hidden tests copied: " + ", ".join(files))
        return None

    def _pipeline(self, step: Step, phase: str) -> ExecOutcome | None:
        sid = step.id
        sdir = self.run_dir / "steps" / sid
        while True:
            st = self._st(sid)
            if self._cancel.is_set():  # a repair that has not started edited nothing, so it can be repeated
                return self._cancelled(sid, "need_repair" if phase == "repair" else phase)
            self._set_step(sid, phase=phase)
            if phase == "checks":
                if (stop := self._post_checks(step)) is not None:
                    return stop
                phase = "tests"
            elif phase == "tests":
                state = self._tests(sid, sdir)
                if state == "cancelled":
                    return self._cancelled(sid, "tests")
                if state == "infra":  # the container could not run the tests: nothing failed, so nothing goes to repair
                    err = (self._st(sid)["tests"] or {}).get("error") or "the sandbox could not run the tests"
                    self._set_step(sid, status="pending", error=err, stage="sandbox", resume_phase="tests")
                    return self._stop("failed", sid, f"sandbox could not run the tests for {sid}: {err}. Nothing was sent to "
                                      "repair. Fix it, then `orch resume`.")  # fmt: skip
                if state == "broken":
                    tests = self._st(sid)["tests"] or {}
                    self._set_step(sid, status="failed", error=tests.get("error") or "tests could not run", stage="tests")
                    return self._stop("failed", sid, f"tests could not run for {sid}: {tests.get('error')}")
                if state == "fail":
                    self._set_step(sid, repair_ctx={"reasons": ["tests"], "issues": []})
                    phase = "need_repair"
                    continue
                has_diff = bool(workspace.diff_uncommitted(self.wt).strip())
                phase = "review" if self.cfg.review == "per_step" and has_diff else "commit"
            elif phase == "review":
                result = self._review(step, sdir)
                if isinstance(result, ExecOutcome):
                    return result
                if result.verdict == "reject":
                    issues = [i.model_dump() for i in result.blocking_issues]
                    self._set_step(sid, repair_ctx={"reasons": ["review"], "issues": issues})
                    phase = "need_repair"
                    continue
                phase = "commit"
            elif phase == "need_repair":
                if st["rounds_used"] >= self.cfg.max_repair_rounds:
                    return self._exhausted(step)
                phase = "repair"
            elif phase == "repair":
                if (stop := self._repair(step, sdir)) is not None:
                    return stop
                phase = "checks"
            elif phase == "commit":
                return self._commit(step, sdir)
            else:
                raise ExecError(f"unknown phase {phase!r}")

    @property
    def _branch(self) -> str:
        return workspace.branch_name(self.run_dir.name)

    def _check_git_state(self, sid: str) -> ExecOutcome | None:
        """Stop when the worktree's HEAD or branch moved since the step began (H3/H4)."""
        base = self._st(sid).get("base_sha")
        problem = workspace.check_head(self.wt, base, self._branch) if base else None
        if problem is None:
            return None
        self._set_step(sid, status="failed", error=problem, stage="git_state_changed", resume_phase=None)
        return self._stop("failed", sid, f"git_state_changed: {problem}")

    def _post_checks(self, step: Step) -> ExecOutcome | None:
        sid = step.id
        if (stop := self._check_git_state(sid)) is not None:
            return stop
        changed = workspace.changed_files(self.wt)  # the truth, not report.files_changed
        extra = outside_plan(changed, step.files + (self._st(sid).get("hidden_files") or []))
        if extra:
            self._warn(sid, "files outside the step's plan: " + ", ".join(extra))
        self._set_step(sid, changed_files=changed)
        approved = {(a["file"], a["rule"]) for a in self._st(sid)["approved"]}  # per file AND rule
        hits: list[dict] = []
        selfhost = is_self_hosting_repo(self.repo.path)
        for f in changed:
            for rule in classify(f, self.cfg.post_checks, selfhost):
                hits.append({"file": f, "rule": rule})
        for item in workspace.removed_tests(self.wt):
            hits.append({"file": item, "rule": "tests_removed"})
        hits = [h for h in hits if (h["file"], h["rule"]) not in approved]
        if not hits:
            return None
        rules = list(dict.fromkeys(h["rule"] for h in hits))
        files = [h["file"] for h in hits]
        self._set_step(sid, status="awaiting_approval", stage="post_check", rule=", ".join(rules), flagged=files,
                       flagged_items=hits)  # fmt: skip
        return self._stop("awaiting_approval", sid, f"{', '.join(rules)}: " + ", ".join(files))

    # -- tests --
    def _tests(self, sid: str, sdir: Path) -> str:
        """'pass' | 'fail' | 'broken' | 'cancelled'. In repair rounds the quick retest runs first; only the full command gates."""
        st = self._st(sid)
        in_repair = bool(st["rounds"])
        sfx = f"_r{st['rounds_total']}" if in_repair else ""
        cur = st["rounds"][-1] if in_repair else None
        has_retest = in_repair and self.retest_command and self.retest_command != self.test_command
        if has_retest and self.repo.sandbox == "docker":
            if sid not in self._retest_skipped:  # `--lf` needs a cache; a fresh container has none, so it would run it all
                self._retest_skipped.add(sid)
                self.log(f"[{sid}] sandbox: the quick retest is skipped (a fresh container has no --lf cache); running the full tests")
        elif has_retest:
            ok, info = self._run_cmd(self.retest_command, sdir / f"retest{sfx}.txt")
            if info.get("cancelled"):
                return "cancelled"
            if cur is not None:
                cur["retest"] = info
            self._save()
            if info.get("unrunnable"):
                return "broken"
            if not ok:
                self._set_step(sid, last_failure=f"retest{sfx}.txt")
                return "fail"
        ok, info = self._run_cmd(self.test_command, sdir / f"tests{sfx}.txt")
        if info.get("cancelled"):
            return "cancelled"
        if cur is not None:
            cur["tests"] = info
        self._set_step(sid, tests=info)
        if info.get("infra"):
            return "infra"
        if info.get("unrunnable"):
            return "broken"
        if not ok:
            self._set_step(sid, last_failure=f"tests{sfx}.txt")
            return "fail"
        return "pass"

    def _run_cmd(self, command: str, out_file: Path) -> tuple[bool, dict]:
        """Run a config command on the worktree. Pass/fail by exit code only. For a `sandbox: docker` repo it runs in the
        container (sandbox.run_tests); a container problem is reported as `infra`, never as a failed test."""
        t0 = time.perf_counter()
        try:
            argv = shlex.split(command)
        except ValueError as e:
            return False, {"exit_code": None, "passed": False, "error": f"bad test_command: {e}", "duration_s": 0,
                           "unrunnable": True}  # fmt: skip
        if self.repo.sandbox == "docker":
            return self._run_sandboxed(command, argv, out_file, t0)
        out = run_process(argv, cwd=self.wt, env=child_env(passthrough=self.repo.env_passthrough), timeout_s=TEST_TIMEOUT_S,
                          cancel=self._cancel)  # fmt: skip
        if out.cancelled:
            return False, {"exit_code": None, "passed": False, "error": "cancelled", "duration_s": 0, "unrunnable": False,
                           "cancelled": True}  # fmt: skip
        text = f"$ {command}\n[exit {out.returncode}]\n{out.stdout}\n--- stderr ---\n{out.stderr}\n"
        if out.timed_out:
            text += "\n[timed out]\n"
        out_file.write_text(text, encoding="utf-8")
        passed = out.returncode == 0 and not out.timed_out and not out.not_found
        err = "timed out" if out.timed_out else ("test command not found" if out.not_found else "")
        return passed, {
            "exit_code": out.returncode, "passed": passed, "error": err,
            "duration_s": round(time.perf_counter() - t0, 1), "unrunnable": out.not_found,
        }  # fmt: skip

    def _warm_source(self):
        """The warm step's folder: this run's base commit plus the dependency files you approved (never the worktree)."""
        return warm.warm_tree(self.repo.path, self.wt, self.meta["exec"]["base_sha"], self.run_dir.name,
                              self.cfg.post_checks.dependency, warm.approved_dependency_files(self.meta))  # fmt: skip

    def _run_sandboxed(self, command: str, argv: list[str], out_file: Path, t0: float) -> tuple[bool, dict]:
        base = {"sandbox": "docker", "unrunnable": False}
        try:  # the path is read back from meta.json, which the builder may have been able to write: check it right here
            src = workspace._guard(self.wt, self.repo.path, self._branch)
        except workspace.GuardError as e:
            return False, {**base, "exit_code": None, "passed": False, "error": f"worktree refused: {e}", "duration_s": 0,
                           "unrunnable": True}  # fmt: skip
        res = sandbox.run_tests(self.repo, self.cfg.sandbox, src, argv, self.run_dir.name, warm_src=self._warm_source,
                                timeout_s=TEST_TIMEOUT_S, cancel=self._cancel, log=self.log)  # fmt: skip
        if res.kind == "cancelled":
            return False, {**base, "exit_code": None, "passed": False, "error": "cancelled", "duration_s": 0, "cancelled": True}
        text = f"$ {command}\n[sandbox: docker]\n[exit {res.exit_code}]\n{res.stdout}\n--- stderr ---\n{res.stderr}\n"
        if res.kind == "timed_out":
            text += "\n[timed out]\n"
        if res.kind in ("infra", "unrunnable"):
            text += f"\n[sandbox: {res.detail}]\n"
        out_file.write_text(text, encoding="utf-8")
        err = {"timed_out": "timed out", "unrunnable": "test command not found", "infra": res.detail}.get(res.kind, "")
        info = {**base, "exit_code": res.exit_code, "passed": res.passed, "error": err,
                "duration_s": round(time.perf_counter() - t0, 1), "unrunnable": res.kind == "unrunnable"}  # fmt: skip
        if res.kind == "infra":
            info["infra"] = True
        return res.passed, info

    # -- review --
    def _review(self, step: Step, sdir: Path) -> review_mod.Review | ExecOutcome:
        assert self.plan is not None
        sid = step.id
        diff_path = sdir / "diff.patch"
        diff_path.write_text(workspace.diff_uncommitted(self.wt), encoding="utf-8")
        schema = review_mod.load_schema_file()
        role_text = reviewer_instructions()

        def full_prompt(entry: Entry) -> str:
            _, inline = reviewer_args(entry.agent, role_text, sdir.resolve())
            return review_prompt(self.plan, step, diff_path.resolve(), self.test_command, inline,
                                 self._st(sid).get("hidden_files") or None)  # fmt: skip

        def call(make: Callable[[Entry], tuple[str, str | None]]) -> AgentResult:
            """make(entry) -> (prompt, resume_id). Args are per entry: a fallback to agy runs in --mode plan."""

            def req(entry: Entry) -> AgentRequest:
                args, _ = reviewer_args(entry.agent, role_text, sdir.resolve())
                p, resume_id = make(entry)
                return AgentRequest(prompt=p, cwd=self.wt, model=entry.model, timeout_s=REVIEW_TIMEOUT_S,
                                    json_schema=schema, resume_id=resume_id, extra_args=args)  # fmt: skip

            return self._agent(sid, "reviewer", req)

        self.log(f"[{sid}] reviewing")
        first = call(lambda e: (full_prompt(e), None))
        first_entry = self.last_entry
        if not first.ok:
            return self._agent_stop(sid, "reviewer", first, "review")
        review, errors = _parse_json(first, review_mod.Review)
        if review is None:
            feedback = "Your review was invalid:\n" + "\n".join(f"- {e}" for e in errors) + "\nReturn the corrected JSON review."
            bad = json.dumps(first.structured, indent=2) if first.structured is not None else first.text

            def retry_prompt(e: Entry) -> tuple[str, str | None]:
                if e == first_entry and first.session_id:  # same entry: its session already holds the step and the diff
                    return feedback, first.session_id
                # another entry (the router hopped) has seen nothing: full prompt + the bad output + the feedback
                return f"{full_prompt(e)}\n\n## Previous review (invalid)\n{bad}\n\n{feedback}", None

            second = call(retry_prompt) if first.session_id else None
            if second is not None and not second.ok and second.error_kind in (ErrorKind.RATE_LIMITED, ErrorKind.CANCELLED):
                return self._agent_stop(sid, "reviewer", second, "review")
            if second is None or not second.ok:
                second = call(lambda e: (f"{full_prompt(e)}\n\n## Previous review (invalid)\n{bad}\n\n{feedback}", None))
            if not second.ok:
                return self._agent_stop(sid, "reviewer", second, "review")
            review, errors = _parse_json(second, review_mod.Review)
            if review is None:
                self._set_step(sid, status="failed", stage="reviewer", error="reviewer output invalid: " + "; ".join(errors))
                return self._stop("failed", sid, "reviewer returned an invalid review twice")
        st = self._st(sid)
        st["reviews"].append({"round": st["rounds_total"], "verdict": review.verdict, "summary": review.summary,
                              "issues": [i.model_dump() for i in review.issues]})  # fmt: skip
        if st["rounds"]:
            st["rounds"][-1]["verdict"] = review.verdict
        self._save()
        minor = [i for i in review.issues if i.severity == "minor"]
        self.log(f"[{sid}] review: {review.verdict} ({len(review.blocking_issues)} blocking, {len(minor)} minor)")
        return review

    # -- repair --
    def _repair(self, step: Step, sdir: Path) -> ExecOutcome | None:
        assert self.plan is not None
        sid = step.id
        st = self._st(sid)
        n = st["rounds_total"] + 1
        ctx = st.get("repair_ctx") or {"reasons": ["tests"], "issues": []}
        rin = sdir / "repair_input" / f"round{n}"  # the ONLY folder the repair agent may read besides the repo
        rin.mkdir(parents=True, exist_ok=True)
        (rin / "diff.patch").write_text(workspace.diff_uncommitted(self.wt), encoding="utf-8")
        tail = tail_lines(sdir / st["last_failure"], TAIL_LINES) if "tests" in ctx["reasons"] and st.get("last_failure") else ""
        (rin / "test_tail.txt").write_text(tail or "(no test failure this round)\n", encoding="utf-8")
        (rin / "review_issues.json").write_text(json.dumps(ctx["issues"], indent=2) + "\n", encoding="utf-8")
        stop, sc = self._shim_begin(sid, "repair", "need_repair", rin.resolve())
        if stop is not None:
            return stop
        sandboxed = sc is not None
        prompt = repair_prompt(self.plan, step, ctx, tail, rin.resolve(), shim.SHIM_NAME if sandboxed else self.test_command,
                               self.retest_command, st["answers"], st.get("hidden_files") or None,
                               sandboxed=sandboxed)  # fmt: skip
        args = repair_args(self.test_command, self.retest_command, repair_instructions(), rin.resolve(), sandboxed=sandboxed)
        env = shim.shim_env(sc.handle, TEST_TIMEOUT_S) if sc else {}
        schema = load_schema_file()

        session_entry = st.get("session_entry")

        def call(allow_resume: bool) -> AgentResult:
            """Resume the builder/last repair session only on the entry that created it; any other entry starts fresh."""

            def req(entry: Entry) -> AgentRequest:
                resume = bool(allow_resume and st.get("session_id") and entry.label == session_entry)
                return AgentRequest(prompt=(RESUME_HEADER + prompt) if resume else prompt, cwd=self.wt, model=entry.model,
                                    timeout_s=REPAIR_TIMEOUT_S, json_schema=schema, env_overrides=env,
                                    resume_id=st["session_id"] if resume else None, extra_args=args)  # fmt: skip

            return self._agent(sid, "repair", req)

        before = st["roles_tokens"].get("repair", 0)
        self.log(f"[{sid}] repair round {st['rounds_used'] + 1}/{self.cfg.max_repair_rounds}: " + " + ".join(ctx["reasons"]))
        mode, resume_failed = "fresh", False
        result: AgentResult | None = None
        try:
            if st.get("session_id"):
                result = call(True)
                if result.ok or result.error_kind in (ErrorKind.RATE_LIMITED, ErrorKind.CANCELLED):
                    mode = "resumed" if (self.last_entry and self.last_entry.label == session_entry) else "fresh"
                else:
                    self.log(f"[{sid}] resume failed ({result.error_kind.value}); using a fresh call")
                    result, mode, resume_failed = None, "fresh", True
            if result is None:
                result = call(False)
        finally:
            self._shim_end(sid, "repair", sc)  # containers swept, shim files checked and removed, on every way out
        if result.error_kind == ErrorKind.CANCELLED:  # no round is counted; a killed repair left partial edits: rebuild
            return self._cancelled(sid, None)
        report = _parse_report(result) if result.ok else None
        if not result.ok:
            if result.error_kind == ErrorKind.RATE_LIMITED:
                outcome = "rate_limited"
            else:
                outcome = f"failed: {result.error_kind.value}"
        elif report is not None and report.blocked:
            outcome = "blocked"
        else:
            outcome = "ok"
        called = self.last_called  # False only when every entry was cooling and nothing was called
        st = self._st(sid)
        if called:  # a repair call that was made counts as a round whatever its outcome
            st["rounds"].append({
                "n": n, "reasons": ctx["reasons"], "session": mode, "resume_failed": resume_failed, "outcome": outcome,
                "tokens": st["roles_tokens"].get("repair", 0) - before, "retest": None, "tests": None, "verdict": None,
            })  # fmt: skip
            self._set_step(sid, rounds_used=st["rounds_used"] + 1, rounds_total=n)
        if (stop := self._shim_tamper(sid, "repair", sc)) is not None:
            return stop
        if not result.ok:
            return self._agent_stop(sid, "repair", result, "need_repair")
        if report is None:
            self._warn(sid, "repair reply was not a valid report; relying on git and the tests")
        elif report.blocked:
            if (stop := self._shim_infra_block(sid, "repair", sc, "need_repair")) is not None:
                return stop
            self._set_step(sid, status="needs_input", question=report.question, stage="repair")
            return self._stop("needs_input", sid, f"repair is blocked: {report.question}")
        return None

    def _exhausted(self, step: Step) -> ExecOutcome:
        sid = step.id
        st = self._st(sid)
        ctx = st.get("repair_ctx") or {"reasons": [], "issues": []}
        parts = []
        if "tests" in ctx["reasons"]:
            parts.append(f"tests still fail (see {self.run_dir / 'steps' / sid / (st.get('last_failure') or 'tests.txt')})")
        if ctx["issues"]:
            top = "; ".join(
                f"{i['file']}{':' + str(i['line']) if i.get('line') else ''} {i['problem']}"[:100] for i in ctx["issues"][:3]
            )
            parts.append(f"{len(ctx['issues'])} blocker/major review issue(s): {top}")
        summary = f"after {st['rounds_used']} repair round(s): " + "; ".join(parts)
        self._set_step(sid, status="awaiting_approval", stage="repairs_exhausted", rule="tests_fail_after_3_repairs",
                       summary=summary, resume_phase=None)  # fmt: skip
        return self._stop("awaiting_approval", sid, summary)

    def _commit(self, step: Step, sdir: Path) -> ExecOutcome | None:
        sid = step.id
        st = self._st(sid)
        with self._critical():
            return self._commit_locked(step, sdir, st)

    def _commit_locked(self, step: Step, sdir: Path, st: dict) -> ExecOutcome | None:
        sid = step.id
        sha = None
        intent = st.get("commit_intent") or {}
        if self._crash_commit_sid == sid and intent.get("tree") and intent.get("base_sha"):
            # the process died after `git commit`, before meta was saved: accept HEAD only if it is exactly the commit
            # orch recorded (parent and tree), never because of its message
            sha = workspace.step_commit_at_head(self.wt, intent["base_sha"], intent["tree"], self._branch)
        self._crash_commit_sid = None
        if sha is None:
            if (stop := self._check_git_state(sid)) is not None:
                return stop

            def record_intent(tree: str) -> None:  # saved before `git commit` runs
                self._set_step(sid, commit_intent={"base_sha": st.get("base_sha"), "tree": tree})

            sha = workspace.commit_step(self.wt, sid, step.title, st.get("changed_files") or [], self._branch,
                                        on_staged=record_intent)  # fmt: skip
        (sdir / "diff.patch").write_text(workspace.diff(self.wt, f"{sha}^", sha), encoding="utf-8")
        self._set_step(sid, status="done", commit=sha, phase=None, resume_phase=None, repair_ctx=None)
        self._emit(StepFinished, step_id=sid, commit=sha)
        self.log(f"[{sid}] done {sha[:8]}")
        return None
