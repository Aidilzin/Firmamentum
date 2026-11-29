"""Golden files for what the shell prints: `tests/golden/shell/<name>.txt`, ASCII and without colour.

`ORCH_UPDATE_GOLDEN=1 uv run pytest tests/test_shell_*.py` rewrites them; review the diff before committing."""

from __future__ import annotations

import os
from pathlib import Path

from golden_helpers import GOLDEN_DIR, scrub

SHELL_GOLDEN_DIR = GOLDEN_DIR / "shell"


def check(name: str, text: str, tmp_path: Path) -> None:
    got = scrub(text, tmp_path)
    path = SHELL_GOLDEN_DIR / f"{name}.txt"
    if os.environ.get("ORCH_UPDATE_GOLDEN"):
        SHELL_GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(got, encoding="utf-8", newline="\n")
        return
    assert path.is_file(), f"no golden file shell/{path.name}; run with ORCH_UPDATE_GOLDEN=1 and review it"
    assert got == path.read_text(encoding="utf-8"), f"output differs from tests/golden/shell/{path.name}"
