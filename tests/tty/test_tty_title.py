"""An agent CLI must not reach orch's terminal: `claude` sets the title of the console it runs in."""

import ctypes
import time

import pytest


def alive(pid: int) -> bool:
    handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


@pytest.mark.parametrize("key", ["\x1b", "\x03"], ids=["esc", "ctrl-c"])
def test_an_agent_cannot_take_the_tab_title_and_still_stops(tty, tmp_path, key):
    gate = tmp_path / "gate"
    s = tty(env={"ORCH_TTY_FAKE": "title", "ORCH_TTY_GATE": str(gate)})
    s.wait_for_prompt()
    s.type("/plan add storage")
    s.send("\r")
    s.wait_for("[y/N]")
    s.send("y\r")
    deadline = time.monotonic() + 20
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    pid = int(gate.read_text())  # it has tried both ways by now
    assert alive(pid)
    assert "orch" in s.title and "demo" in s.title
    assert "HIJACKED" not in s.raw  # not for a moment, neither the title nor the text
    s.send(key)
    s.wait_for("cancelled by you")
    deadline = time.monotonic() + 10
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid)
