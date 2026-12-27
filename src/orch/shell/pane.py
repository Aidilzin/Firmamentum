"""The transcript pane of the full-screen shell: which rows of the block log are on the screen, and how it scrolls.

Only what is visible is drawn. A block is cut into pieces (one item of its body, and at most PIECE_LINES lines of a long text), the
drawn rows of the last pieces are kept, and the view remembers the piece at its top instead of a line number, so new output
and a new width never move it. Everything here belongs to the thread that draws."""

from __future__ import annotations

from bisect import bisect_left
from collections import OrderedDict
from dataclasses import replace
from typing import Any, Callable, NamedTuple

from prompt_toolkit.data_structures import Point
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType

from ..theme import Theme
from .blocks import Block, BlockLog, Shown
from .console import to_rows
from .draw import Words
from .toolbar import Fragments

PIECE_LINES = 200
PIECE_CHARS = 20_000  # a longer line is cut too, or one line of a minified file would hold up the screen
MAX_ROWS = 20_000  # drawn rows that are kept
WHEEL_ROWS = 3


class Key(NamedTuple):
    """Where a piece is: the block, the item of its body, and where in its text it starts. In the order of the screen."""

    seq: int
    item: int = 0
    start: int = 0


class Piece(NamedTuple):
    key: Key
    body: Any
    end: int | None = None  # None: not cut


class Spot(NamedTuple):
    """The first row on the screen while the view is scrolled up."""

    key: Key
    row: int
    of: int  # how many rows the piece had, to find the place again at another width


def _cuts(text: str) -> list[tuple[int, int]]:
    """Where a long text is cut: (start, end) of each piece. The line end between two pieces belongs to neither."""
    out, start = [], 0
    while True:
        end, last = start, start
        for _ in range(PIECE_LINES):
            last = text.find("\n", end)
            if last == -1 or last - start > PIECE_CHARS:
                break
            end = last + 1
        else:
            out.append((start, last))
            start = end
            continue
        if last == -1 and len(text) - start <= PIECE_CHARS:
            out.append((start, len(text)))
            return out
        if end > start:  # up to the line before the one that is too long
            out.append((start, end - 1))
            start = end
        else:
            out.append((start, start + PIECE_CHARS))
            start += PIECE_CHARS


def pieces(block: Block) -> list[Piece]:
    out = []
    for i, item in enumerate(block.body):
        text = item.text if isinstance(item, Words) else item
        if isinstance(text, str) and (len(text) > PIECE_CHARS or text.count("\n") >= PIECE_LINES):
            out += [Piece(Key(block.seq, i, start), item, end) for start, end in _cuts(text)]
        else:
            out.append(Piece(Key(block.seq, i), item))
    return out


def _dropped_line(n: int) -> Words:
    return Words(f"older output was dropped ({n} block{'' if n == 1 else 's'})", "dim")


class Pane:
    """The view of one block log. `spot` None means it follows the newest line."""

    def __init__(self, log: BlockLog) -> None:
        self.log = log
        self.spot: Spot | None = None
        self.width, self.height = 80, 20  # of the last draw
        self._theme: Theme | None = None
        self._shown: Shown | None = None
        self._pieces: list[Piece] = []
        self._keys: list[Key] = []
        self._cut: dict[int, list[Piece]] = {}  # the pieces of each block
        self._rows: OrderedDict[Key, list[Fragments]] = OrderedDict()
        self._kept = 0  # rows in it

    @property
    def following(self) -> bool:
        return self.spot is None

    # ---- the pieces and their rows ----
    def _sync(self) -> None:
        """Look at the log again if it changed."""
        shown = self.log.snapshot()
        if self._shown is not None and shown.version == self._shown.version:
            return
        self._shown = shown
        self._cut = {b.seq: self._cut.get(b.seq) or pieces(b) for b in shown.blocks}
        self._pieces = [Piece(Key(0, 0, shown.dropped), _dropped_line(shown.dropped))] if shown.dropped else []
        for cut in self._cut.values():
            self._pieces += cut
        self._keys = [p.key for p in self._pieces]
        if not self._pieces:
            self.spot = None

    def _draw(self, i: int) -> list[Fragments]:
        piece = self._pieces[i]
        rows = self._rows.get(piece.key)
        if rows is not None:
            self._rows.move_to_end(piece.key)
            return rows
        body = piece.body
        if piece.end is not None:
            text = (body.text if isinstance(body, Words) else body)[piece.key.start : piece.end]
            body = replace(body, text=text) if isinstance(body, Words) else text
        assert self._theme is not None
        rows = self._rows[piece.key] = to_rows((body,), self._theme, self.width)
        self._kept += len(rows)
        while self._kept > MAX_ROWS and len(self._rows) > 1:
            self._kept -= len(self._rows.popitem(last=False)[1])
        return rows

    # ---- places ----
    def _bottom(self) -> tuple[int, int]:
        """(piece, row) at the top of the screen when the newest line is on its last row."""
        need = self.height
        for i in range(len(self._pieces) - 1, -1, -1):
            n = len(self._draw(i))
            if n >= need:
                return i, n - need
            need -= n
        return 0, 0

    def _place(self) -> tuple[int, int]:
        """(piece, row) at the top of the screen now. A piece that was dropped gives way to the oldest one left."""
        end = self._bottom()
        if self.spot is None:
            return end
        i = bisect_left(self._keys, self.spot.key)
        if i >= len(self._pieces):
            return end
        row = 0
        if self._keys[i] == self.spot.key:
            n = len(self._draw(i))
            row = self.spot.row if n == self.spot.of else self.spot.row * n // max(1, self.spot.of)
        return min((i, row), end)

    def _go(self, i: int, row: int) -> None:
        """Put this row at the top, or follow again when that shows the newest line."""
        if (i, row) >= self._bottom():
            self.spot = None
        else:
            self.spot = Spot(self._keys[i], row, len(self._draw(i)))

    # ---- drawing ----
    def window(self, theme: Theme, width: int, height: int) -> list[Fragments]:
        """The rows on the screen, at most `height` (fewer when there is not that much)."""
        if (theme, width) != (self._theme, self.width):
            self._rows.clear()
            self._kept = 0
        self._theme, self.width, self.height = theme, width, height
        self._sync()
        if not self._pieces:
            return []
        i, row = self._place()
        out = self._draw(i)[row:][:height]
        while len(out) < height and i + 1 < len(self._pieces):
            i += 1
            out = out + self._draw(i)[: height - len(out)]
        return out

    # ---- scrolling ----
    def scroll(self, rows: int) -> None:
        """Down by `rows`, or up when it is negative."""
        self._sync()
        if not self._pieces or self._theme is None or (rows > 0 and self.following):
            return
        i, row = self._place()
        row += rows
        while row < 0 and i > 0:
            i -= 1
            row += len(self._draw(i))
        while row >= len(self._draw(i)) and i + 1 < len(self._pieces):
            row -= len(self._draw(i))
            i += 1
        self._go(i, max(0, row))

    def page(self, step: int) -> None:
        """A page up (-1) or down (1), less two rows so you keep your place."""
        self.scroll(step * max(1, self.height - 2))

    def oldest(self) -> None:
        self._sync()
        if self._pieces and self._theme is not None:
            self._go(0, 0)

    def newest(self) -> None:
        self.spot = None


class PaneControl(UIControl):
    """The pane as a prompt_toolkit control. It never has the focus: the keys are the box's."""

    def __init__(self, pane: Pane, get_theme: Callable[[], Theme], on_drag: Callable[[], None] = lambda: None) -> None:
        self.pane, self.get_theme, self.on_drag = pane, get_theme, on_drag

    def is_focusable(self) -> bool:
        return False

    def create_content(self, width: int, height: int) -> UIContent:
        rows = self.pane.window(self.get_theme(), width, height)
        return UIContent(get_line=lambda i: rows[i], line_count=len(rows), cursor_position=Point(0, 0), show_cursor=False)

    def mouse_handler(self, mouse_event: MouseEvent):
        kind = mouse_event.event_type
        if kind == MouseEventType.SCROLL_UP:
            self.pane.scroll(-WHEEL_ROWS)
        elif kind == MouseEventType.SCROLL_DOWN:
            self.pane.scroll(WHEEL_ROWS)
        elif kind == MouseEventType.MOUSE_MOVE:  # reported only while a button is down
            self.on_drag()
        else:
            return NotImplemented
        return None
