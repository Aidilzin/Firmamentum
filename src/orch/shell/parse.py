"""parse_line: one logical input line to a Command, a Task, Empty or a ParseError. Pure; nothing here runs anything.

A quote at the start of a word groups words (`"two words"`); an apostrophe inside a word is just a letter. A backslash is NOT an
escape, so `C:\\work\\x` stays as typed. A backslash at the end of a line, which the prompt joins, is also accepted here.
A line starting with `!` is refused: orch is not a general shell."""

from __future__ import annotations

import difflib
import shlex
from dataclasses import dataclass, field
from typing import Mapping

from .registry import Spec


@dataclass(frozen=True)
class Command:
    spec: Spec
    args: tuple[str, ...] = ()
    flags: Mapping[str, tuple[str, ...] | bool] = field(default_factory=dict)  # --name -> values, or True

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def text(self) -> str:
        """The positional words joined with single spaces (for `/run <task...>`)."""
        return " ".join(self.args)

    def flag(self, name: str) -> bool:
        return name in self.flags

    def values(self, name: str) -> tuple[str, ...]:
        v = self.flags.get(name, ())
        return v if isinstance(v, tuple) else ()


@dataclass(frozen=True)
class Task:
    text: str


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class ParseError:
    message: str


Parsed = Command | Task | Empty | ParseError


def tokens(text: str) -> list[str]:
    """Split on white space. A quote groups words only at the start of a word, so `the user's login` is left alone; the
    quotes around a group are removed. Raises ValueError for a group that is never closed."""
    lex = shlex.shlex(text, posix=False)
    lex.whitespace_split = True
    lex.commenters = ""
    return [w[1:-1] if len(w) >= 2 and w[0] in "\"'" and w[-1] == w[0] else w for w in lex]


def _unknown(kind: str, given: str, known: list[str], prefix: str = "", fallback: str = "") -> str:
    near = difflib.get_close_matches(given, known, n=1)
    return f"Unknown {kind} {prefix}{given}." + (f" Did you mean {prefix}{near[0]}?" if near else fallback)


def parse_line(text: str, registry: Mapping[str, Spec]) -> Parsed:
    text = text.replace("\\\r\n", " ").replace("\\\n", " ").strip()
    if not text:
        return Empty()
    if text.startswith("!"):
        return ParseError("orch is not a general shell, so a line cannot start with `!`. Use your terminal for that.")
    if not text.startswith("/"):
        return Task(text)
    try:
        words = tokens(text)
    except ValueError:
        return ParseError("A quote is not closed.")
    name = words[0][1:].lower()
    if not name:
        return ParseError("Type a command after `/`. /help lists them.")
    spec = registry.get(name)
    if spec is None:
        return ParseError(_unknown("command", name, sorted(registry), "/", " Try /help."))
    return _bind(spec, words[1:])


def _bind(spec: Spec, words: list[str]) -> Parsed:
    args: list[str] = []
    flags: dict[str, tuple[str, ...] | bool] = {}
    i, only_args = 0, False
    while i < len(words):
        w = words[i]
        i += 1
        if only_args or not w.startswith("--") or w == "--":
            if w == "--" and not only_args:
                only_args = True
            else:
                args.append(w)
            continue
        flag, eq, inline = w.partition("=")
        if flag not in spec.flags:
            return ParseError(_unknown("flag", flag, sorted(spec.flags)) + f" Usage: {spec.usage}")
        arg = spec.flags[flag]
        if arg is None:  # an on/off flag
            if eq:
                return ParseError(f"{flag} takes no value. Usage: {spec.usage}")
            flags[flag] = True
            continue
        if eq:
            value = inline
        elif i < len(words) and not (words[i].startswith("--") and words[i] in spec.flags):
            value, i = words[i], i + 1
        else:
            return ParseError(f"{flag} needs a value. Usage: {spec.usage}")
        have = flags.get(flag, ())
        if have and not arg.repeatable:
            return ParseError(f"{flag} was given twice. Usage: {spec.usage}")
        flags[flag] = (*have, value) if isinstance(have, tuple) else (value,)
    need = sum(a.required for a in spec.positionals)
    if len(args) < need:
        return ParseError(f"/{spec.name} needs {spec.positionals[len(args)].name or 'more input'}. Usage: {spec.usage}")
    if len(args) > len(spec.positionals) and not spec.rest_text:
        return ParseError(f"/{spec.name} takes at most {len(spec.positionals)} argument(s). Usage: {spec.usage}")
    return Command(spec, tuple(args), flags)
