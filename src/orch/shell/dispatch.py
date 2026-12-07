"""Run one parsed line. Session commands live here, quick commands in quick.py; the run commands come later.

A handler returns False only to leave the shell. Expected problems (a bad config, no such run) are printed as
`Error: ...` and never raised out of `dispatch`."""

from __future__ import annotations

from typing import Callable

from .. import services
from ..config import ROLE_NAMES, ConfigError
from ..runs import RunNotFound
from ..theme import THEME_NAMES, demon_label
from .console import ShellConsole
from . import transcript
from .parse import Command, Empty, ParseError, Parsed, Task
from .registry import COMMANDS, REGISTRY
from .quick import QUICK_COMMANDS
from .state import ShellSession
from .types import Confirm

Handler = Callable[[ShellSession, Command, ShellConsole, Confirm], bool]


# What happens to a line typed while a job works. `now`: runs at once. `refuse`: it acts on a run's state, so running it later, unseen,
# would be unsafe. Everything else is queued and runs, with its own question, when the job has ended.
NOW = frozenset({"status", "stop", "usage", "cooldowns", "help", "theme", "exit"})
REFUSE = frozenset({"exec", "resume", "approve", "answer", "reject", "merge", "clean", "use", "repo"})


def during_run(parsed: Parsed) -> str:
    """`now`, `refuse` or `queue` for a line typed while a job works."""
    if isinstance(parsed, (Empty, ParseError)):
        return "now"
    if isinstance(parsed, Task):
        return "queue"
    if parsed.name in NOW:
        return "now"
    return "refuse" if parsed.name in REFUSE else "queue"


def refusal(name: str) -> str:
    return f"/{name} waits for nothing: a run is working and its state is still changing. Use it after the run stops (the status row says when), or /stop first."


def dispatch(shell: ShellSession, parsed: Parsed, console: ShellConsole, confirm: Confirm) -> bool:
    """False means leave the shell."""
    if isinstance(parsed, Empty):
        return True
    if isinstance(parsed, ParseError):
        console.line(parsed.message, "warning")
        return True
    if isinstance(parsed, Task):
        runcmds.task(shell, parsed.text, console)
        return True
    handler = COMMAND_HANDLERS.get(parsed.name)
    if handler is None:
        console.line(f"/{parsed.name} is not built into the shell yet. From your terminal: orch {parsed.name} ...", "warning")
        return True
    try:
        return handler(shell, parsed, console, confirm)
    except (ConfigError, services.ServiceError, RunNotFound) as e:
        console.error(getattr(e, "message", None) or str(e))
        return True


# ---- session commands ----


def _exit(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    return False


def _help(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    if cmd.args:
        name = cmd.args[0].lstrip("/").lower()
        spec = REGISTRY.get(name)
        if spec is None:
            console.error(f"no command /{name}. /help lists them.")
            return True
        lines = [spec.usage, "", spec.summary]
        if spec.aliases:
            lines.append("also: " + ", ".join(f"/{a}" for a in spec.aliases))
        if spec.confirm:
            lines.append(f"asks first: {spec.confirm}")
        console.lines(lines)
        return True
    width = max(len(s.name) for s in COMMANDS) + 2
    console.lines([f"/{s.name:<{width}}{s.summary}" for s in COMMANDS] + ["", "/help <command> shows the usage. ? on an empty line lists the keys. Ctrl-C clears the line; Ctrl-D leaves."])
    return True


def _repo(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    session = shell.session
    if not cmd.args:
        cfg, current = session.config, session.repo()
        rows = [f"{'*' if current.name == name else ' '} {name:<14}{(cfg.base_dir / r.path).resolve()}" for name, r in cfg.repos.items()]
        if current.name is None:
            rows.append(f"* {current.path.name:<14}{current.path}  (not in config.yaml)")
        console.lines(rows or ["(no repos configured)"])
        return True
    repo = session.repo(cmd.args[0])  # a ConfigError leaves the old repo in place
    keep = repo.name or str(repo.path)
    session.set_repo(keep)
    shell.run_id = shell.newest_run()
    shell.invalidate()
    shell.remember(repo=keep)
    shell.start_transcript()  # sessions are kept per repo: a new repo starts a new transcript
    console.line(f"repo: {repo.name or repo.path.name}  {repo.path}")
    return True


def _use(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    run_dir = shell.find_run_dir(cmd.args[0])
    shell.run_id = run_dir.name
    shell.invalidate()
    console.line(f"current run: {run_dir.name}")
    return True


def _role(item: str) -> str:
    return item.partition("=")[0].strip()


def _model(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    session = shell.session
    if cmd.args == ("reset",):
        session.set_overrides([])
        console.line("model overrides cleared")
        return True
    if cmd.args:
        old = session.overrides
        merged = {_role(i): i for i in old}  # a new value for a role replaces its old one
        merged.update({_role(i): i for i in cmd.args})
        session.set_overrides(list(merged.values()))
        try:
            session.config  # validates every override
        except ConfigError:
            session.set_overrides(list(old))
            raise
    overridden = {_role(i) for i in session.overrides}
    cfg = session.config
    console.lines([
        f"{demon_label(role):<10}{role:<10}{cfg.roles[role][0].label}" + ("  (override)" if role in overridden else "")
        for role in ROLE_NAMES if cfg.roles.get(role)
    ])  # fmt: skip
    return True


def _theme(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    session = shell.session
    if not cmd.args:
        console.line(f"theme: {session.theme.name}")
        return True
    name = cmd.args[0].lower()
    if name not in THEME_NAMES:
        console.error(f"unknown theme {cmd.args[0]!r}; valid: {', '.join(THEME_NAMES)}")
        return True
    session.set_theme(name)
    shell.remember(theme=name)
    console.line(f"theme: {name}")
    warning = shell.background_warning()
    if warning:
        console.line(warning, "warning")
    return True


def _ascii(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    session = shell.session
    if cmd.args:
        word = cmd.args[0].lower()
        if word not in ("on", "off"):
            console.error(f"say /ascii on or /ascii off, not {cmd.args[0]!r}")
            return True
        session.set_ascii(word == "on")
    on = session.theme.ascii
    note = "  (this terminal cannot show the glyphs)" if on and cmd.args and cmd.args[0].lower() == "off" else ""
    console.line(f"ascii: {'on' if on else 'off'}{note}")
    return True


def _clear(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    console.clear()
    return True


def _forget(shell: ShellSession, cmd: Command, console: ShellConsole, confirm: Confirm) -> bool:
    """Delete every saved transcript (of every repo, this session's included); the session goes on and records from here."""
    found = [p for p in shell.transcript_dir.glob("*.jsonl") if transcript.read_header(p) is not None] if shell.transcript_dir.is_dir() else []
    if not found:
        console.line("No saved session transcripts.")
        return True
    if not confirm(REGISTRY["forget"].confirm or "Delete the saved transcripts?"):
        console.line("Kept.")
        return True
    shell.close_transcript()
    removed = 0
    for p in found:
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    shell.start_transcript()
    console.line(f"Deleted {removed} saved session transcript{'' if removed == 1 else 's'}.")
    return True


SESSION_COMMANDS: dict[str, Handler] = {
    "exit": _exit, "help": _help, "repo": _repo, "use": _use, "model": _model, "theme": _theme, "ascii": _ascii, "clear": _clear, "forget": _forget,
}  # fmt: skip
from . import runcmds  # noqa: E402 - after the handlers it shares types with

RUN_COMMANDS: dict[str, Handler] = {
    "run": runcmds.run_cmd, "plan": runcmds.plan_cmd, "exec": runcmds.exec_cmd, "resume": runcmds.resume_cmd,
    "approve": runcmds.approve_cmd, "answer": runcmds.answer_cmd, "reject": runcmds.reject_cmd, "merge": runcmds.merge_cmd, "ask": runcmds.ask_cmd, "stop": runcmds.stop_cmd,
}  # fmt: skip
COMMAND_HANDLERS: dict[str, Handler] = {**SESSION_COMMANDS, **QUICK_COMMANDS, **RUN_COMMANDS}
