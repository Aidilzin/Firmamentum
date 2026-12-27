"""The transcript pane of the full-screen shell: what it shows, how it scrolls, and what it costs at its limits. No terminal."""

import statistics
import time
import tracemalloc

import pytest

from orch.shell import pane as pane_mod
from orch.shell.blocks import MAX_BLOCKS, MAX_CHARS, BlockLog
from orch.shell.console import ShellConsole, to_ansi
from orch.shell.draw import Words, activity_body, demon_body
from orch.shell.pane import MAX_ROWS, Pane
from orch.theme import Theme

DARK, PLAIN = Theme("dark"), Theme("dark", color=False, ascii_=True)


def filled(n=100, theme=PLAIN, width=40, height=10, **limits):
    log = BlockLog(**limits)
    for i in range(1, n + 1):
        log.add("out", (f"line {i}",))
    pane = Pane(log)
    pane.window(theme, width, height)
    return log, pane


def seen(pane, theme=None, width=None, height=None):
    rows = pane.window(theme or pane._theme, width or pane.width, height or pane.height)
    return ["".join(t for _, t in row) for row in rows]


# ---- what is shown ----


def test_the_rows_are_what_inline_mode_prints():
    c = ShellConsole(lambda: PLAIN, write=lambda s: None, width=60)
    c.echo("/run a\nb")
    c.line("plain\n\ntwo\ttabs\n")
    c.print("", Words("word " * 30, "dim"), "")
    c.demon("reviewer", "looks fine " * 12)
    c.activity("builder", "Edit", "src/a.py")
    c.replay("-- resumed", [("echo", "/runs"), ("out", "x\ny")])
    c.error("bad \x1b[31m thing")
    printed = "".join(to_ansi(b.body, PLAIN, 60) for b in c.log.blocks)
    assert [r.rstrip() for r in seen(Pane(c.log), PLAIN, 60, 200)] == [r.rstrip() for r in printed.split("\n")[:-1]]


def test_colours_come_from_the_theme_of_the_moment():
    log = BlockLog()
    log.add("out", (Words("bad", "error"),))
    pane = Pane(log)
    assert pane.window(DARK, 40, 5) == [[("fg:#ff6b6b", "bad")]]
    assert pane.window(Theme("light"), 40, 5) == [[("fg:#c62828", "bad")]]
    assert pane.window(PLAIN, 40, 5) == [[("", "bad")]]


def test_it_follows_the_newest_line_until_you_scroll_up():
    log, pane = filled()
    assert seen(pane) == [f"line {i}" for i in range(91, 101)]
    log.add("out", ("new",))
    assert seen(pane)[-1] == "new" and pane.following


def test_new_output_never_moves_a_view_that_is_scrolled_up():
    log, pane = filled()
    pane.scroll(-3)
    before = seen(pane)
    assert before == [f"line {i}" for i in range(88, 98)] and not pane.following
    for i in range(50):
        log.add("out", (f"new {i}",))
        assert seen(pane) == before
    pane.newest()
    assert seen(pane)[-1] == "new 49"


def test_pages_steps_and_ends():
    _, pane = filled()
    pane.page(-1)
    assert seen(pane)[0] == "line 83"  # ten rows, less two
    pane.scroll(-1)
    assert seen(pane)[0] == "line 82"
    pane.oldest()
    assert seen(pane)[0] == "line 1"
    pane.page(-1)
    assert seen(pane)[0] == "line 1"
    pane.page(1)
    assert seen(pane)[0] == "line 9"
    for _ in range(20):
        pane.page(1)
    assert pane.following and seen(pane)[-1] == "line 100"  # reaching the end follows again


def test_a_short_transcript_does_not_scroll():
    _, pane = filled(4)
    pane.scroll(-3)
    pane.oldest()
    assert pane.following and seen(pane) == ["line 1", "line 2", "line 3", "line 4"]


def test_a_new_width_or_theme_keeps_the_same_text_at_the_top():
    log = BlockLog()
    for i in range(60):
        log.add("out", (f"{i:02d} " + "word " * 20,))
    pane = Pane(log)
    pane.window(PLAIN, 60, 10)
    pane.scroll(-41)
    first = seen(pane)[0]
    for width in (30, 100, 45, 60):
        top = pane.window(PLAIN, width, 10)
        assert pane.spot.key.seq == int(first[:2]) + 1 if first[:2].isdigit() else top
    seq = pane.spot.key.seq
    pane.window(DARK, 60, 10)
    assert pane.spot.key.seq == seq


def test_clear_empties_the_view_and_follows_again():
    log, pane = filled()
    pane.scroll(-5)
    log.clear()
    assert seen(pane) == [] and pane.following
    pane.scroll(-5)
    log.add("out", ("after",))
    assert seen(pane) == ["after"]


# ---- the limits ----


def test_a_dim_line_at_the_top_says_that_older_output_was_dropped():
    log, pane = filled(30, limit=20, theme=DARK)
    pane.oldest()
    rows = pane.window(DARK, 40, 10)
    assert rows[0] == [("fg:#8a90b0", "older output was dropped (10 blocks)")] and rows[1] == [("", "line 11")]
    log.clear()
    log.add("out", ("x",))
    assert seen(pane) == ["x"]


def test_when_the_text_you_look_at_is_dropped_you_see_the_oldest_that_is_left():
    log, pane = filled(30, limit=30)
    pane.oldest()
    assert seen(pane)[0] == "line 1"
    pane.scroll(1)
    for i in range(10):
        log.add("out", (f"new {i}",))
    assert seen(pane)[0] == "line 11"


def test_the_log_is_capped_by_characters_and_the_newest_block_always_stays():
    log = BlockLog(max_chars=100)
    for i in range(5):
        log.add("out", (f"{i}" * 40,))
    assert [b.body[0][0] for b in log.blocks] == ["3", "4"] and log.snapshot().dropped == 3
    log.add("out", ("x" * 500,))
    assert len(log) == 1


# ---- long text ----


@pytest.mark.parametrize("text", [
    "\n".join(f"row {i}" for i in range(1000)), "\n" * 450, "a\n" * 399 + "end", "z" * 45_000, "ab\n" + "y" * 50_000 + "\nlast\n", "",
], ids=["lines", "blank", "newline-end", "one-line", "long-line", "empty"])  # fmt: skip
def test_the_pieces_of_a_long_text_hold_all_of_it_once(text):
    log = BlockLog()
    block = log.add("out", (text,))
    cut = pane_mod.pieces(block)
    parts = [text[p.key.start : p.end] for p in cut]
    at = 0
    for p, part in zip(cut, parts):
        assert text[at : p.key.start] in ("", "\n") and part.count("\n") < pane_mod.PIECE_LINES and len(part) <= pane_mod.PIECE_CHARS
        at = p.key.start + len(part)
    assert at == len(text)


def test_a_long_text_scrolls_row_by_row_across_its_pieces():
    log = BlockLog()
    log.add("out", ("\n".join(f"row {i}" for i in range(1000)),))
    pane = Pane(log)
    pane.window(PLAIN, 40, 7)
    pane.oldest()
    got = seen(pane)[:1]
    while not pane.following:
        pane.scroll(1)
        got.append(seen(pane)[-1] if pane.following else seen(pane)[0])
    assert got[:993] == [f"row {i}" for i in range(993)] and got[-1] == "row 999"


# ---- speed and memory, at the limits ----


def full_log():
    """2,000 blocks of the kinds a long session has, and as much text as the log keeps."""
    log = BlockLog()
    long = "\n".join(f"+    changed line {i} of a diff that a person will scroll through" for i in range(2000))
    for i in range(MAX_BLOCKS):
        if i % 20 == 0:
            log.add("out", (Words(long[: MAX_CHARS // 105], "text"),))
        elif i % 2:
            log.add("activity", activity_body("builder", "Edit", f"src/practice/file_{i}.py", 0))
        else:
            log.add("demon", demon_body("reviewer", f"step {i} looks fine, with a sentence about why"))
    return log


def test_a_screen_is_drawn_in_a_few_milliseconds_at_the_limits():
    log = full_log()
    assert len(log) == MAX_BLOCKS and log._chars > 0.9 * MAX_CHARS
    pane = Pane(log)
    cold, warm, moved = [], [], []
    for i in range(20):
        for theme, into in ((DARK if i % 2 else PLAIN, cold), (DARK if i % 2 else PLAIN, warm)):
            start = time.perf_counter()
            pane.window(theme, 109, 40)
            into.append(time.perf_counter() - start)
        log.add("out", ("one more",))
        start = time.perf_counter()
        pane.scroll(-20)
        pane.window(pane._theme, 109, 40)
        moved.append(time.perf_counter() - start)
    ms = {k: round(statistics.median(v) * 1000, 2) for k, v in {"cold": cold, "warm": warm, "new block and scroll": moved}.items()}
    print(ms)
    assert ms["cold"] < 50 and ms["warm"] < 5 and ms["new block and scroll"] < 50, ms


def test_memory_stays_under_the_limit_after_scrolling_through_everything():
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        pane = Pane(full_log())
        pane.window(DARK, 109, 40)
        end = time.monotonic() + 20
        while pane._kept < MAX_ROWS * 0.9 and time.monotonic() < end:
            pane.scroll(-400)
            pane.window(DARK, 109, 40)
        used = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    print(f"{used / 1e6:.1f} MB, {pane._kept} rows")
    assert pane._kept <= MAX_ROWS and used < 50_000_000
