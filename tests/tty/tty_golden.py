"""Screen goldens for the tty tests: `tests/golden/tty/<name>.txt` holds the screen as a real terminal shows it (Unicode, 100x30)
and the window title. The one thing that differs between runs, the repo's temporary path, is masked.

`ORCH_UPDATE_GOLDEN=1 uv run pytest tests/tty` rewrites them; review the diff before committing."""

from __future__ import annotations

import os
import re
from pathlib import Path

from golden_helpers import GOLDEN_DIR, scrub

TTY_GOLDEN_DIR = GOLDEN_DIR / "tty"
_REPO_VALUE = re.compile(r"(repo {5}\s*)(…?\S*proj)")


def screen_text(shell, tmp_path: Path) -> str:
    def mask(m: re.Match) -> str:
        return m.group(1) + "<REPO>".ljust(len(m.group(2)))

    lines = [_REPO_VALUE.sub(mask, line) for line in scrub(shell.text(), tmp_path).split("\n")]
    return "\n".join(lines) + f"\n--- title: {shell.title}\n"


def check(name: str, shell, tmp_path: Path) -> None:
    got = screen_text(shell, tmp_path)
    path = TTY_GOLDEN_DIR / f"{name}.txt"
    if os.environ.get("ORCH_UPDATE_GOLDEN"):
        TTY_GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(got, encoding="utf-8", newline="\n")
        return
    assert path.is_file(), f"no golden file tty/{path.name}; run with ORCH_UPDATE_GOLDEN=1 and review it"
    assert got == path.read_text(encoding="utf-8"), f"the screen differs from tests/golden/tty/{path.name}:\n{got}"
