"""What a slash command looks like: the types the parser, completion and /help all read.

The table of real commands is `COMMANDS` at the bottom of this module."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping


class ArgKind(Enum):
    """What an argument is, which is what completion offers for it."""

    RUN = "run"  # a run id prefix of the session repo, or @last
    REPO = "repo"  # a configured repo name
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


def index(specs: list[Spec]) -> dict[str, Spec]:
    """Name and aliases to spec. A name used twice is a bug in the table."""
    out: dict[str, Spec] = {}
    for spec in specs:
        for name in (spec.name, *spec.aliases):
            if name in out:
                raise ValueError(f"command name {name!r} is registered twice")
            out[name] = spec
    return out
