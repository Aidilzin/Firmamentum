"""The demo a person starts by hand (demo.py): the whole run on the full screen, and what its guard refuses."""

import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent


def places():
    return {p for p in os.listdir(tempfile.gettempdir()) if p.startswith("orch-demo-")}


def test_the_demo_shows_a_whole_run_and_reaches_nothing_real(tty, tmp_path):
    before = places()
    t = tty(program=[sys.executable, str(HERE / "demo.py")], size=(34, 110), env={"ORCH_DEMO_SPEED": "10"})
    t.wait_for_prompt(timeout=20)
    assert "Demo: the agents are scripted" in t.text()
    t.type("/repo " + str(HERE.parents[1]).replace("\\", "/") + "\r")
    t.wait_for("the demo works only in its own practice repo")
    t.type("/doctor\r")
    t.wait_for("checks:", timeout=20)
    t.type("/clear\r")
    t.send("\x1b[A\x1b[A\x1b[A\x1b[A")  # Up to the line that is ready in the history
    t.wait_for("/run add a slug helper")
    t.send("\r")
    t.wait_for("[y/N]")
    t.type("y\r")
    t.wait_for(re.compile(r"Edit src/slug\.py"), timeout=20)
    t.wait_for("needs you", timeout=30)
    t.wait_for("/approve s2")
    t.type("/approve\r")
    t.wait_for("[y/N]")
    t.type("y\r")
    t.wait_for("Result: done", timeout=30)
    assert "Loschmidt" in t.text()
    t.type("/exit\r")
    assert t.wait_exit() == 0
    assert places() <= before  # it cleaned up after itself
