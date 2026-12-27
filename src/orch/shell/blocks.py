"""The shell transcript as a list of rendered blocks, not raw prints.

A block is one thing the shell showed: a line you typed, a piece of output, an agent's text. It holds what was said and what it
means (draw.py), not the ANSI that was written, so the same list can be drawn again at another width or in another theme. `ShellConsole` builds one block for everything it shows."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from typing import Any

from .draw import chars

MAX_BLOCKS = 2000  # the oldest are dropped; the transcript file and the terminal scrollback keep their own history
MAX_CHARS = 8_000_000  # of text in the blocks, for a few very long ones

KINDS = ("echo", "out", "demon", "replay", "activity")  # a line typed, shell output, agent text, an earlier session, a tool call


@dataclass(frozen=True)
class Block:
    seq: int  # order in this shell, starting at 1
    kind: str  # one of KINDS
    body: tuple[Any, ...]  # what is drawn (draw.py): Words, Drawn or str (untrusted text), rendered with the theme and width of the moment
    recorded: bool  # False: the transcript file never sees it (agent text, a replay, a plan or a diff)
    role: str | None = None  # a demon role, for the colour of its section
    run_id: str | None = None
    call_id: int | None = None  # an `activity` block: which agent call it belongs to


@dataclass(frozen=True)
class Shown:
    """The log at one moment, for the thread that draws."""

    version: int  # changes with every change
    blocks: tuple[Block, ...]  # oldest first
    dropped: int  # how many older blocks the limits took since the last `clear`


class BlockLog:
    """What this shell has shown, oldest first, at most `limit` blocks and `max_chars` characters (the newest block always stays). One
    thread writes it; any thread may take a `snapshot`. The lock is held only to change or copy the list, never to draw."""

    def __init__(self, limit: int = MAX_BLOCKS, max_chars: int = MAX_CHARS) -> None:
        self.limit, self.max_chars = limit, max_chars
        self._blocks: deque[Block] = deque()
        self._chars = 0
        self._seq = 0
        self._dropped = 0
        self._lock = threading.Lock()
        self._shown: Shown | None = None
        self._version = 0

    def add(self, kind: str, body: tuple[Any, ...], *, recorded: bool = True, role: str | None = None, run_id: str | None = None,
            call_id: int | None = None) -> Block:  # fmt: skip
        size = sum(map(chars, body))
        with self._lock:
            self._seq += 1
            block = Block(self._seq, kind, body, recorded, role, run_id, call_id)
            self._blocks.append(block)
            self._chars += size
            while len(self._blocks) > self.limit or (self._chars > self.max_chars and len(self._blocks) > 1):
                self._chars -= sum(map(chars, self._blocks.popleft().body))
                self._dropped += 1
            self._changed()
        return block

    def clear(self) -> None:
        """Forget what was shown (/clear), so a repaint cannot bring it back. The numbering goes on."""
        with self._lock:
            self._blocks.clear()
            self._chars = self._dropped = 0
            self._changed()

    def _changed(self) -> None:
        self._version += 1
        self._shown = None

    def snapshot(self) -> Shown:
        with self._lock:
            if self._shown is None:
                self._shown = Shown(self._version, tuple(self._blocks), self._dropped)
            return self._shown

    @property
    def blocks(self) -> list[Block]:
        return list(self.snapshot().blocks)

    def __len__(self) -> int:
        return len(self._blocks)
