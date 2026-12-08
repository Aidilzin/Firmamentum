"""Resizing the window: the screen is cleared and the newest blocks are printed again at the new width, so no old copy of the box's
top border stays behind. (pyte does not re-wrap like Windows Terminal, so the wrapped copies themselves cannot appear here; what is
checked is that orch repaints at the final width and leaves no border line outside the box.)"""

import time

BOX_CHARS = set("─│╭╮╰╯ ")


def _border_only(line: str) -> bool:
    return bool(line.strip()) and set(line) <= BOX_CHARS


def test_after_resizing_the_screen_is_repainted_at_the_final_width(tty):
    s = tty()
    s.wait_for_prompt()
    for word in ("alpha", "bravo", "charlie"):
        s.type(f"/help {word}")
        s.send("\r")
        s.wait_for(f"› /help {word}")
        s.settle()
    mark = len(s.raw)
    for cols in (90, 80, 70, 60, 50, 60, 80, 100):  # in steps, as dragging the window edge does
        s.resize(30, cols)
        time.sleep(0.35)  # a drag holds each width for a moment; the box looks at the width every 0.1 s
    time.sleep(0.6)  # past the debounce
    text = s.settle()
    after = s.raw[mark:]
    assert "\x1b[2J" in after and "\x1b[3J" not in after  # the visible screen was cleared (pyte cannot show the re-wrapped rows, so look at what was sent); never the scrollback
    lines = text.split("\n")
    first = next(i for i, line in enumerate(lines) if "› /help alpha" in line)  # the welcome card (its own edges) is above this
    box = [i for i, line in enumerate(lines) if i > first and _border_only(line) and "─" in line]
    assert len(box) == 2 and box[1] - box[0] == 2, text  # the box's own top and bottom border, and nothing else
    assert "› /help charlie" in text  # the newest blocks were printed again
    assert all(len(line) <= 100 for line in lines)
    s.type("/exit")
    s.send("\r")
    assert s.wait_exit() == 0
