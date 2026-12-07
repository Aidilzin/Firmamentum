"""Claude Code PreToolUse hook: run the full suite before any `git commit`; block the commit if it fails.

Only exit code 2 blocks, so nothing here may fail open: every error, a test failure and a timeout all exit 2.
Only input that is clearly not a commit (or not a Bash call) exits 0.

It tests the WORKING TREE, not what is staged. So every commit must stage everything it changed, or the suite
can pass on files the commit does not contain.
"""

import datetime
import json
import os
import re
import subprocess
import sys

TIMEOUT_S = 840  # below the hook's own 900 s limit in settings.json
COMMIT = re.compile(r"(^|[;&|(\s])git\s+((-[cC]\s+\S+|-\S+)\s+)*commit\b")


def log(line: str) -> None:
    """Append to %LOCALAPPDATA%/orch/hook.log, so it can be seen whether the hook fired at all. Never raises."""
    try:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        path = os.path.join(base, "orch", "hook.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {line}\n")
    except OSError:
        pass


def main() -> int:
    data = json.load(sys.stdin)
    command = (data.get("tool_input") or {}).get("command") or ""
    matched = bool(COMMIT.search(command))
    log(f"{'COMMIT' if matched else 'skip'} {command[:200]!r}")
    if not matched:
        return 0
    try:
        done = subprocess.run(
            ["uv", "run", "pytest", "-q", "-n", "4"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        log("timeout")
        print(f"Commit blocked: tests timed out after {TIMEOUT_S} s.", file=sys.stderr)
        return 2
    log(f"pytest exit {done.returncode} in {os.getcwd()}: {(done.stdout.strip().splitlines() or [''])[-1]}")
    if done.returncode != 0:
        tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-40:])
        print(f"Commit blocked: `uv run pytest -q -n 4` failed (exit {done.returncode}).\n{tail}", file=sys.stderr)
        return 2
    return 0


try:
    code = main()
except BaseException as e:  # noqa: BLE001 - nothing may fail open
    log(f"hook error {e!r}")
    print(f"Commit blocked: the test hook itself failed: {e!r}", file=sys.stderr)
    code = 2
log(f"exit {code}")
sys.exit(code)
