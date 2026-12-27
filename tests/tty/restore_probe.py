"""Puts text, a title and a cursor on the console, runs a command, and compares the console before and after through the Windows API.

Run as `python restore_probe.py <facts file> <command...>` inside the ConPTY. The facts file gets the exit code and both states."""

import ctypes
import json
import signal
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

K = ctypes.WinDLL("kernel32", use_last_error=True)
K.SetConsoleCtrlHandler(None, False)  # as in launch.py


class Info(ctypes.Structure):
    _fields_ = [("size", wintypes._COORD), ("cursor", wintypes._COORD), ("attr", wintypes.WORD), ("window", wintypes.SMALL_RECT), ("most", wintypes._COORD)]


class Cursor(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("visible", wintypes.BOOL)]


K.CreateFileW.restype = wintypes.HANDLE
K.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
K.ReadConsoleOutputCharacterW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes._COORD, ctypes.POINTER(wintypes.DWORD)]
for name in ("GetConsoleScreenBufferInfo", "GetConsoleCursorInfo", "GetConsoleMode"):
    getattr(K, name).argtypes = [wintypes.HANDLE, ctypes.c_void_p]
K.CloseHandle.argtypes = [wintypes.HANDLE]


def state() -> dict:
    out, inp = (K.CreateFileW(name, 0xC0000000, 3, None, 3, 0, None) for name in ("CONOUT$", "CONIN$"))
    info, cursor, in_mode, out_mode = Info(), Cursor(), wintypes.DWORD(), wintypes.DWORD()
    K.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
    K.GetConsoleCursorInfo(out, ctypes.byref(cursor))
    K.GetConsoleMode(inp, ctypes.byref(in_mode))
    K.GetConsoleMode(out, ctypes.byref(out_mode))
    rows = []
    for y in range(info.window.Top, info.window.Bottom + 1):
        text, n = ctypes.create_unicode_buffer(info.size.X + 1), wintypes.DWORD()
        K.ReadConsoleOutputCharacterW(out, text, info.size.X, wintypes._COORD(0, y), ctypes.byref(n))
        rows.append(text.value.rstrip())
    title = ctypes.create_unicode_buffer(1024)
    K.GetConsoleTitleW(title, 1024)
    K.CloseHandle(out)
    K.CloseHandle(inp)
    return {"text": "\n".join(rows).rstrip(), "cursor": [info.cursor.X, info.cursor.Y - info.window.Top], "visible": bool(cursor.visible),
            "in_mode": in_mode.value, "out_mode": out_mode.value, "title": title.value}  # fmt: skip


signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the command (it gets the default back below)
signal.signal(signal.SIGBREAK, lambda *a: None)
K.SetConsoleTitleW("OLD TITLE")
for i in range(1, 6):
    print(f"old line {i}", flush=True)
print("half a line", end="", flush=True)
time.sleep(0.2)
before = state()
code = subprocess.call(sys.argv[2:])
at = time.time()
time.sleep(0.2)
facts = {"code": code, "at": at, "before": before, "after": state()}
Path(sys.argv[1]).write_text(json.dumps(facts), encoding="utf-8")
print("\nPROBE DONE", flush=True)
time.sleep(1)
