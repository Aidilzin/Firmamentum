"""The shell transcript as a list of rendered blocks, not raw prints.

A block is one thing the shell showed: a line you typed, a piece of output, an agent's text. It holds the renderables it was
made from (rich objects or plain text), not the ANSI that was written, so a front end that owns the whole screen (6e) can draw
the same list again at another width or in another theme. `ShellConsole` builds one block for everything it shows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_BLOCKS = 2000  # the oldest are dropped; the transcript file and the terminal scrollback keep their own history

KINDS = ("echo", "out", "demon", "replay", "activity")  # a line typed, shell output, agent text, an earlier session, a tool call


@dataclass(frozen=True)
class Block:
    seq: int  # order in this shell, starting at 1
    kind: str  # one of KINDS
    body: tuple[Any, ...]  # what is drawn: rich renderables or str (untrusted text); rendered with the theme and width of the moment
    recorded: bool  # False: the transcript file never sees it (agent text, a replay)
    role: str | None = None  # a demon role, for the colour of its section
    run_id: str | None = None
    call_id: int | None = None  # an `activity` block: which agent call it belongs to


class BlockLog:
    """Every block this shell has shown, oldest first, capped at MAX_BLOCKS. Owned by the main thread."""

    def __init__(self, limit: int = MAX_BLOCKS) -> None:
        self.limit = limit
        self._blocks: list[Block] = []
        self._seq = 0

    def add(self, kind: str, body: tuple[Any, ...], *, recorded: bool = True, role: str | None = None, run_id: str | None = None,
            call_id: int | None = None) -> Block:  # fmt: skip
        self._seq += 1
        block = Block(self._seq, kind, body, recorded, role, run_id, call_id)
        self._blocks.append(block)
        if len(self._blocks) > self.limit:
            del self._blocks[: len(self._blocks) - self.limit]
        return block

    def clear(self) -> None:
        """Forget what was shown (/clear), so a repaint cannot bring it back. The numbering goes on."""
        self._blocks.clear()

    @property
    def blocks(self) -> list[Block]:
        return list(self._blocks)

    def __len__(self) -> int:
        return len(self._blocks)
