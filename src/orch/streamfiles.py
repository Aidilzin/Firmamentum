"""The raw stream files of a run: each CLI's stdout, saved as it arrives, next to the run's other files."""

from __future__ import annotations

from pathlib import Path

STREAM_GLOBS = ("*_stream_*.jsonl", "steps/*/*_stream_*.jsonl")  # scout and planner at the top, the rest under their step


def stream_path(folder: Path, role: str) -> Path:
    """Where the next call of `role` saves the raw stream of its CLI: the first number not taken in `folder`."""
    n = 1
    while (path := folder / f"{role}_stream_{n}.jsonl").exists():
        n += 1
    return path


def remove_streams(run_dir: Path) -> int:
    """Delete the saved raw streams of a run (they hold everything its agents read). Returns how many were deleted."""
    removed = 0
    for pattern in STREAM_GLOBS:
        for path in Path(run_dir).glob(pattern):
            try:
                path.unlink()
            except OSError:  # in use: a call is still writing it
                continue
            removed += 1
    return removed
