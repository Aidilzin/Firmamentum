"""Every way out of a full-screen application gives the terminal back as it was: text, cursor, title and console modes, read
through the Windows console API by restore_probe.py."""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
BREAK = "\x1b[3;70;3;1;8;1_"  # Ctrl+Break as ConPTY takes it


def probe(tty, tmp_path, command, keys, up="APP IS UP", **kw):
    facts = tmp_path / "facts.json"
    t = tty(program=[sys.executable, str(HERE / "restore_probe.py"), str(facts), *command], **kw)
    shown = t.wait_for(up)
    assert "old line" not in shown  # the other screen
    keys(t)
    t.wait_for("PROBE DONE", timeout=20)
    return json.loads(facts.read_text(encoding="utf-8")), t


@pytest.mark.parametrize("key,code,says", [("q", 0, ""), ("e", 1, "Error: the app failed"), ("x", 130, ""), (BREAK, 130, "")],
                         ids=["exit", "error", "at-once", "ctrl-break"])  # fmt: skip
def test_the_terminal_is_given_back(tty, tmp_path, key, code, says):
    facts, t = probe(tty, tmp_path, [sys.executable, str(HERE / "screen_app.py")], lambda t: t.send(key))
    before, after = facts["before"], facts["after"]
    assert facts["code"] == code
    assert after["text"].startswith(before["text"]) and after["text"][len(before["text"]) :].strip() == says
    if not says:
        assert after == before
    assert {k: after[k] for k in ("title", "visible", "in_mode", "out_mode")} == {k: before[k] for k in ("title", "visible", "in_mode", "out_mode")}
    text = t.text()
    assert "old line 1" in text and "half a line" in text and "APP IS UP" not in text and t.title == "OLD TITLE"
    for mode in (1000, 1002, 1006, 1049, 2004, 2026):  # whatever was turned on was turned off after it
        assert t.raw.rfind(f"\x1b[?{mode}h") < t.raw.rfind(f"\x1b[?{mode}l") or f"\x1b[?{mode}h" not in t.raw, mode
