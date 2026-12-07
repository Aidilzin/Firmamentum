"""What a slash command looks like: the types the parser, completion and /help all read.

The table of real commands is `COMMANDS` at the bottom of this module. Every flag of a quick or run command is a flag
of its one-shot twin (a test checks that), so the two cannot drift apart."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping


class ArgKind(Enum):
    """What an argument is, which is what completion offers for it."""

    RUN = "run"  # a run id prefix of the session repo, or @last
    REPO = "repo"  # a configured repo name
    STEP = "step id"  # any step of the current run
    STEP_WAITING = "step"  # a step of the current run that waits for you
    ROLE_MODEL = "role=model"
    PATH = "path"
    AGENT = "agent"  # claude | agy
    THEME = "theme"  # dark | light
    ONOFF = "on|off"
    WINDOW = "window"  # 30m 5h 24h 7d
    COMMAND = "command"  # a slash command name
    TEXT = "text"  # free text: nothing to complete


@dataclass(frozen=True)
class Arg:
    kind: ArgKind
    name: str = ""  # shown in usage and help, e.g. `run`
    required: bool = False
    repeatable: bool = False  # a flag that may be given more than once
    choices: tuple[str, ...] = ()  # a closed set of words (completion offers exactly these)


@dataclass(frozen=True)
class Spec:
    name: str
    summary: str
    usage: str
    kind: str  # session | quick | run: who executes it
    aliases: tuple[str, ...] = ()
    positionals: tuple[Arg, ...] = ()
    flags: Mapping[str, Arg | None] = field(default_factory=dict)  # --name -> its value, or None for an on/off flag
    rest_text: bool = False  # the last positional is free text of any length (`/run <task...>`)
    confirm: str | None = None  # the question asked before it runs, when it costs quota or changes something

    @property
    def needs_argument(self) -> bool:
        """True when the command cannot do anything without more input: a required positional, or free text at the end
        (`/answer`). The slash menu fills such a command in and waits instead of running it."""
        return any(a.required for a in self.positionals) or bool(self.rest_text and self.positionals and self.positionals[-1].kind is ArgKind.TEXT)


def index(specs: list[Spec]) -> dict[str, Spec]:
    """Name and aliases to spec. A name used twice is a bug in the table."""
    out: dict[str, Spec] = {}
    for spec in specs:
        for name in (spec.name, *spec.aliases):
            if name in out:
                raise ValueError(f"command name {name!r} is registered twice")
            out[name] = spec
    return out


# ---- the table ----

_RUN = Arg(ArgKind.RUN, "run")
_STEP = Arg(ArgKind.STEP_WAITING, "step")
_REPO_FLAG = {"--repo": Arg(ArgKind.REPO, "repo")}
_MODEL_FLAG = {"--model": Arg(ArgKind.ROLE_MODEL, "role=model", repeatable=True)}
_HIDDEN_FLAG = {"--hidden-tests": Arg(ArgKind.PATH, "dir")}
_TASK = Arg(ArgKind.TEXT, "task", required=True)

COMMANDS: list[Spec] = [
    # runs that cost quota: the run controller (Phase 6b step 6) executes these
    Spec("run", "plan and execute a task", "/run <task...> [--scout] [--model role=m]... [--hidden-tests DIR] [--repo R]", "run",
         positionals=(_TASK,), flags={"--scout": None, **_MODEL_FLAG, **_HIDDEN_FLAG, **_REPO_FLAG}, rest_text=True,
         confirm="This plans and builds with the models above and uses plan quota."),
    Spec("plan", "ask the planner for a plan", "/plan <task...> [--scout] [--model role=m]... [--repo R]", "run",
         positionals=(_TASK,), flags={"--scout": None, **_MODEL_FLAG, **_REPO_FLAG}, rest_text=True,
         confirm="This makes one planner call and uses plan quota."),
    Spec("exec", "execute a stored plan", "/exec [run] [--model role=m]... [--hidden-tests DIR] [--repo R]", "run",
         positionals=(_RUN,), flags={**_MODEL_FLAG, **_HIDDEN_FLAG, **_REPO_FLAG},
         confirm="This builds the plan and uses plan quota."),
    Spec("resume", "continue a stopped run", "/resume [run] [--force] [--model role=m]... [--repo R]", "run",
         positionals=(_RUN,), flags={"--force": None, **_MODEL_FLAG, **_REPO_FLAG},
         confirm="This continues the run and uses plan quota."),
    Spec("approve", "approve a step that waits", "/approve [step] [--retry] [--model role=m]... [--repo R]", "run",
         positionals=(_STEP,), flags={"--retry": None, **_MODEL_FLAG, **_REPO_FLAG}),
    Spec("answer", "answer a question", "/answer [step] <text...> [--model role=m]... [--repo R]", "run",
         positionals=(_STEP, Arg(ArgKind.TEXT, "text")), flags={**_MODEL_FLAG, **_REPO_FLAG}, rest_text=True),
    Spec("reject", "reject a step and stop the run", "/reject [step] [--repo R]", "run",
         positionals=(_STEP,), flags=_REPO_FLAG, confirm="Reject this step and stop the run?"),
    Spec("merge", "test and merge the run's branch", "/merge [run] [--allow-main] [--repo R]", "run",
         positionals=(_RUN,), flags={"--allow-main": None, **_REPO_FLAG}, confirm="Merge into the current branch if the tests pass? Never pushes."),
    Spec("ask", "one call to one agent", "/ask --agent claude|agy [--model m] <prompt...>", "run",
         positionals=(Arg(ArgKind.TEXT, "prompt", required=True),),
         flags={"--agent": Arg(ArgKind.AGENT, "agent", choices=("claude", "agy")), "--model": Arg(ArgKind.TEXT, "model")},
         rest_text=True, confirm="This makes one call and uses plan quota."),
    Spec("stop", "stop the active run", "/stop", "run"),
    # reading what is stored: nothing here costs quota
    Spec("status", "the full status of a run", "/status [run] [--repo R]", "quick", positionals=(_RUN,), flags=_REPO_FLAG),
    Spec("runs", "runs of the repo, newest first", "/runs [--repo R]", "quick", flags=_REPO_FLAG),
    Spec("show", "a stored plan", "/show [run] [--repo R]", "quick", positionals=(_RUN,), flags=_REPO_FLAG),
    Spec("diff", "the diff of a run or one step", "/diff [run] [--step sN] [--repo R]", "quick",
         positionals=(_RUN,), flags={"--step": Arg(ArgKind.STEP, "step"), **_REPO_FLAG}),
    Spec("clean", "remove a run's worktree", "/clean [run] [--repo R]", "quick", positionals=(_RUN,), flags=_REPO_FLAG),
    Spec("usage", "tokens used per agent and model", "/usage [--window 5h] [--days N]", "quick",
         flags={"--window": Arg(ArgKind.WINDOW, "window"), "--days": Arg(ArgKind.TEXT, "days")}),
    Spec("cooldowns", "usage-limit cooldowns", "/cooldowns [--clear [agent]]", "quick",
         positionals=(Arg(ArgKind.AGENT, "agent", choices=("claude", "agy")),), flags={"--clear": None}),
    Spec("doctor", "check the setup", "/doctor [--live]", "quick", flags={"--live": None}),
    Spec("version", "orch, claude and agy versions", "/version", "quick"),
    Spec("sandbox", "the Docker sandbox: check, or test by hand", "/sandbox check|test [--repo R] [--src DIR] [--retest] [--timeout S] [--probe]",
         "quick", positionals=(Arg(ArgKind.TEXT, "check|test", required=True, choices=("check", "test")),),
         flags={**_REPO_FLAG, "--src": Arg(ArgKind.PATH, "dir"), "--retest": None, "--timeout": Arg(ArgKind.TEXT, "seconds"), "--probe": None}),
    # the shell itself
    Spec("use", "make a run the current one", "/use <run>", "session", positionals=(Arg(ArgKind.RUN, "run", required=True),)),
    Spec("repo", "show or change the repo", "/repo [name|path]", "session", positionals=(Arg(ArgKind.REPO, "name|path"),)),
    Spec("model", "model overrides for later runs", "/model [role=model ...] | reset", "session",
         positionals=(Arg(ArgKind.ROLE_MODEL, "role=model"),), rest_text=True),
    Spec("theme", "dark, light, mono or high-contrast", "/theme [dark|light|mono|high-contrast]", "session",
         positionals=(Arg(ArgKind.THEME, "theme", choices=("dark", "light", "mono", "high-contrast")),)),
    Spec("ascii", "ASCII glyphs on or off", "/ascii [on|off]", "session", positionals=(Arg(ArgKind.ONOFF, "on|off", choices=("on", "off")),)),
    Spec("clear", "clear the screen", "/clear", "session"),
    Spec("forget", "delete the saved session transcripts", "/forget", "session",
         confirm="Delete every saved session transcript? `orch -c` will have nothing to show again."),
    Spec("help", "this list, or one command", "/help [command]", "session", positionals=(Arg(ArgKind.COMMAND, "command"),)),
    Spec("exit", "leave the shell (also Ctrl-D)", "/exit", "session", aliases=("quit",)),
]
REGISTRY: dict[str, Spec] = index(COMMANDS)
