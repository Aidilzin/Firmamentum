"""Tab completion for the prompt. It reads the same command table the parser does, so a new command or flag completes at once.

What it offers, by argument kind: command names; flags not used yet; run ids of the session repo (newest first, with their
status), `@last`; repo names; steps of the current run that wait for you; `role=` and model names; directories; and the
closed word sets (agents, themes, windows). Free text gets nothing. A failure inside the completer shows no suggestions and
never reaches the prompt."""

from __future__ import annotations

import time
from typing import Callable, Iterable, Iterator

from prompt_toolkit.completion import CompleteEvent, Completer, Completion, PathCompleter
from prompt_toolkit.document import Document

from ..config import ROLE_NAMES
from ..runs import list_runs, load_meta
from ..theme import THEME_NAMES, demon_label
from .registry import REGISTRY, Arg, ArgKind, Spec
from .state import StateSource

CACHE_TTL_S = 3.0  # run lists and step lists are read from disk; typing must never wait on that
WINDOWS = ("30m", "5h", "24h", "7d")
FALLBACK_CHOICES = {ArgKind.AGENT: ("claude", "agy"), ArgKind.THEME: THEME_NAMES, ArgKind.ONOFF: ("on", "off"), ArgKind.WINDOW: WINDOWS}
STEP_STATUS = {"approve": ("awaiting_approval",), "reject": ("awaiting_approval",), "answer": ("needs_input",)}  # which steps wait for which command

Candidate = tuple[str, str]  # (the text that replaces what was typed, the dim note beside it)


def split_words(text: str) -> tuple[list[str], str, str | None]:
    """The finished words before the cursor, the word being typed, and its open quote (if any). Quotes are removed."""
    words: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        if text[i] in "\"'":
            close = text.find(text[i], i + 1)
            if close == -1:
                return words, text[i + 1:], text[i]
            words.append(text[i + 1 : close])
            i = close + 1
            continue
        j = i
        while j < n and not text[j].isspace():
            j += 1
        if j == n:
            return words, text[i:], None
        words.append(text[i:j])
        i = j
    return words, "", None


class OrchCompleter(Completer):
    def __init__(self, source: StateSource, clock: Callable[[], float] = time.monotonic) -> None:
        self.source = source
        self._clock = clock
        self._cache: dict[object, tuple[float, object]] = {}

    # ---- the entry point ----
    def get_completions(self, document: Document, complete_event: CompleteEvent) -> Iterator[Completion]:
        try:
            yield from self._complete(document.text_before_cursor, complete_event)
        except Exception:  # a broken completer must not break typing
            return

    def _complete(self, text: str, event: CompleteEvent) -> Iterator[Completion]:
        words, current, _ = split_words(text)
        if not words:
            if current.startswith("/"):
                yield from self._names(current[1:], len(current), prefix="/")
            return
        spec = REGISTRY.get(words[0][1:].lower()) if words[0].startswith("/") else None
        if spec is None:
            return
        used, positionals, pending = _walk(spec, words[1:])
        if current.startswith("--"):
            flag, eq, value = current.partition("=")
            if not eq:
                for name, arg in spec.flags.items():
                    if name.startswith(current) and (name not in used or (arg is not None and arg.repeatable)):
                        yield Completion(name, -len(current), display_meta=(arg.name if arg else "") or "")
                return
            arg = spec.flags.get(flag)
            yield from self._offer(arg, value, spec, words, event)
            return
        arg = spec.flags[pending] if pending else _positional(spec, positionals)
        yield from self._offer(arg, current, spec, words, event)

    def _offer(self, arg: Arg | None, typed: str, spec: Spec, words: list[str], event: CompleteEvent) -> Iterator[Completion]:
        if arg is None:
            return
        if arg.kind is ArgKind.PATH:
            yield from PathCompleter(only_directories=True, expanduser=True).get_completions(Document(typed), event)
            return
        for text, meta in self._candidates(arg, typed, spec, words):
            yield Completion(text, -len(typed), display_meta=meta)

    # ---- candidates by kind ----
    def _candidates(self, arg: Arg, typed: str, spec: Spec, words: list[str]) -> Iterable[Candidate]:
        low = typed.lower()
        choices = arg.choices or FALLBACK_CHOICES.get(arg.kind, ())
        if choices:
            return [(c, "") for c in choices if c.startswith(low)]
        kind = arg.kind
        if kind is ArgKind.RUN:
            return self._runs(low, _flag_value(words, "--repo"))
        if kind is ArgKind.REPO:
            cfg = self.source.box_state().config
            return [(n, str(r.path)) for n, r in (cfg.repos.items() if cfg else []) if n.lower().startswith(low)]
        if kind in (ArgKind.STEP, ArgKind.STEP_WAITING):
            wanted = STEP_STATUS.get(spec.name) if kind is ArgKind.STEP_WAITING else None
            return self._steps(low, wanted, _flag_value(words, "--repo"))
        if kind is ArgKind.ROLE_MODEL:
            return self._role_models(typed)
        if kind is ArgKind.COMMAND:
            return [(n, s.summary) for n, s in REGISTRY.items() if n.startswith(low.lstrip("/")) and n == s.name]
        return []  # TEXT: free text

    def _names(self, typed: str, width: int, prefix: str) -> Iterator[Completion]:
        low = typed.lower()
        for name, spec in REGISTRY.items():
            if name.startswith(low):
                yield Completion(prefix + name, -width, display_meta=spec.summary if name == spec.name else f"= /{spec.name}")

    def _cached(self, key: object, read: Callable[[], object]):
        now = self._clock()
        hit = self._cache.get(key)
        if hit is not None and now - hit[0] < CACHE_TTL_S:
            return hit[1]
        value = read()
        self._cache[key] = (now, value)
        return value

    def _runs(self, low: str, repo_arg: str | None) -> list[Candidate]:
        repo = self.source.box_state().repo(repo_arg)
        runs = self._cached(("runs", str(repo.path)), lambda: list_runs(repo.path))
        out = [("@last", "the newest run")] if "@last".startswith(low) else []
        return out + [(r.run_id, r.shown_status) for r in runs if r.run_id.lower().startswith(low)]  # type: ignore[union-attr]

    def _steps(self, low: str, wanted: tuple[str, ...] | None, repo_arg: str | None) -> list[Candidate]:
        state = self.source.box_state()
        run_dir = state.find_run_dir("@last" if repo_arg else None, repo_arg)
        meta = self._cached(("meta", str(run_dir)), lambda: load_meta(run_dir))
        out = []
        for sid, st in (meta.get("steps") or {}).items():  # type: ignore[union-attr]
            if sid.lower().startswith(low) and (wanted is None or st.get("status") in wanted):
                out.append((sid, f"{st.get('status')} {state.theme.dot} {st.get('title', '')}"[:60]))
        return out

    def _role_models(self, typed: str) -> list[Candidate]:
        role, eq, model = typed.partition("=")
        if not eq:
            return [(f"{r}=", demon_label(r)) for r in ROLE_NAMES if r.startswith(role.lower())]
        cfg = self.source.box_state().config
        if cfg is None or role not in ROLE_NAMES:
            return []
        seen: dict[str, str] = {}
        for r, entries in cfg.roles.items():
            for e in entries:
                if e.model and e.model not in seen:
                    seen[e.model] = f"{e.agent}"
        return [(f"{role}={m}", agent) for m, agent in seen.items() if m.lower().startswith(model.lower())]


def _walk(spec: Spec, words: list[str]) -> tuple[set[str], int, str | None]:
    """Which flags are used, how many positionals are filled, and the flag still waiting for its value (if the last word is one)."""
    used: set[str] = set()
    positionals, pending, i = 0, None, 0
    while i < len(words):
        w = words[i]
        i += 1
        if w.startswith("--") and w != "--":
            flag, eq, _ = w.partition("=")
            if flag not in spec.flags:
                continue
            used.add(flag)
            if spec.flags[flag] is not None and not eq:
                if i < len(words):
                    i += 1  # the next word is its value
                else:
                    pending = flag
        else:
            positionals += 1
    return used, positionals, pending


def _positional(spec: Spec, index: int) -> Arg | None:
    if index < len(spec.positionals):
        return spec.positionals[index]
    return spec.positionals[-1] if spec.rest_text and spec.positionals else None


def _flag_value(words: list[str], flag: str) -> str | None:
    for i, w in enumerate(words):
        if w == flag and i + 1 < len(words):
            return words[i + 1]
        if w.startswith(flag + "="):
            return w.partition("=")[2]
    return None
