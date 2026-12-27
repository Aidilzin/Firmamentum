---
trigger: model_decision
description: Test suite layout, pytest markers (slow, tty, timing), shell pipe/ConPTY helpers, goldens, and pre-commit/merge test gate behavior.
---

# Testing and Gate Rules

## Markers and xdist Groups (`tests/conftest.py`, `pyproject.toml`)
- `slow`: auto-applied to tests that create a git repo, run the executor, or live under `tests/tty/`. Deselect with `-m "not slow"` for the ~12 s quick loop.
- `tty`: auto-applied to `tests/tty/` (ConPTY 100x30 via `pywinpty` + `pyte`, fake adapters selected by `ORCH_TTY_FAKE`). All tty tests share xdist group `"tty"`.
- `timing`: process-tree kill, cancel, lock, and timing-sensitive tests share xdist group `"timing"` under `--dist loadgroup`.
- `faulthandler_timeout = 300`: a stuck test dumps thread stacks after 300 s.
- `COLUMNS`, `LINES`, `TERM`, the colour switches (`NO_COLOR`, `FORCE_COLOR`, `PY_COLORS`, `GITHUB_ACTIONS`, `TTY_COMPATIBLE`, `TTY_INTERACTIVE`) and `GIT_*` are popped in `tests/conftest.py` (and stripped as a backup in `.githooks/pre_commit_tests.py`) so outer terminal wrappers and git hooks cannot alter shell wrapping, colour or temp-repo git calls.
- Autouse fixtures in `tests/conftest.py` isolate `usage.db`, worktree root, and Docker (`DockerSim`). Tests never touch real user state, Docker, or real CLIs.

## Shell Test Helpers and Goldens
- `tests/shell_helpers.py::drive()` closes its pipe after the last key chunk so missing `/exit` becomes EOF (Ctrl-D) and fails fast instead of hanging.
- One-shot CLI goldens live in `tests/golden/`; shell box goldens in `tests/golden/shell/`; ConPTY goldens in `tests/golden/tty/`.

## Pre-Commit and Merge Gates
- `.githooks/pre-commit` runs `.githooks/pre_commit_tests.py`:
  1. Fails closed immediately if there are unstaged changes (`git diff --quiet`) or non-ignored untracked files (`git ls-files --others --exclude-standard`), so the gate tests **exactly** what is being committed.
  2. Runs `uv run pytest -q -n 4` (4 to 8 minutes, depending on power mode and what else runs) inside a Windows Job Object with file-backed output (no pipes) and a 720 s timeout (`ORCH_HOOK_TIMEOUT_S` override). Any failure, timeout, or hook error exits non-zero.
- **Merge commits do not run the pre-commit gate** (`orch merge` runs the repo's full test suite itself before moving the target branch).
