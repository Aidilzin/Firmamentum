"""The shell transcript: what a shell session printed, kept so `orch --continue` can show the last lines again.

One file per shell and per repo: `<data dir>\\transcripts\\<UTC start>-<seq>-<pid>.jsonl`, next to `shell_history` and `shell.json`, never
inside a repo. The first line is a header with the repo, which is what lets `--continue` find "this repo's newest session" with no
index file. Every other line is one record: `echo` (a line you typed), `out` (text the shell printed), `mark` (a note such as
"resumed"), or `run` (the current run id). Records hold plain text only.

What is never stored (the rules the tests pin down):
- credentials: the value of any environment variable that looks like one, and anything shaped like a token, key or password;
- model prompts and raw agent output (`ShellConsole.demon` is not recorded; only text the shell itself printed is);
- the body of a diff or a plan (`private()` records one placeholder line instead);
- the text of `/answer` and `/ask`; a `[y/N]` answer other than yes or no;
- escape sequences and control characters; every line is cut at MAX_LINE characters.
Typed `/run` and `/plan` task text is kept, exactly as `shell_history` keeps it.

A transcript that cannot be written never stops the shell: every write error is swallowed and the transcript just stops growing."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Mapping

DIR_NAME = "transcripts"
VERSION = 1
KEEP_PER_REPO = 5  # transcripts kept for each repo
MAX_AGE_DAYS = 30
MAX_LINE = 500  # characters kept of one line
COMPACT_AT = 1000  # records in one file before it is cut down
COMPACT_TO = 300  # records kept when it is
REPLAY_LINES = 50  # lines `--continue` shows again

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # everything but \n and \t
_SECRET_WORDS = {"KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "AUTH", "CREDENTIAL", "CREDENTIALS", "PRIVATE", "PAT", "APIKEY"}
_SECRET_PARTS = ("TOKEN", "SECRET", "PASSWORD", "APIKEY")
MIN_SECRET = 6  # a shorter environment value ("1", "on") would blank out ordinary words
_SHAPES = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),  # Anthropic and OpenAI style keys
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]{16,}=*"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}"),  # a JWT
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # an AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),  # a Google API key
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}"),  # a Google OAuth access token
    re.compile(r"\b1//[A-Za-z0-9_\-]{30,}"),  # a Google refresh token
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
_ASSIGNED = re.compile(r"(?i)\b((?:password|passwd|secret|token|api[_-]?key|auth[_-]?token)\s*[=:]\s*)\S{4,}")
_PRIVATE_TYPED = re.compile(r"^\s*/(answer|ask)\b", re.I)
REDACTED = "[redacted]"


def _looks_secret(name: str) -> bool:
    up = name.upper()
    return up.startswith("ANTHROPIC_") or any(p in up for p in _SECRET_PARTS) or bool(_SECRET_WORDS & set(up.split("_")))


class Redactor:
    """Blanks out secrets: the values of the environment variables that look like credentials, and strings shaped like tokens."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        values = {v for k, v in (env or {}).items() if v and len(v) >= MIN_SECRET and _looks_secret(k)}
        self._values = sorted(values, key=len, reverse=True)  # the longest first, so a value inside another is not left behind

    def clean(self, text: str) -> str:
        for v in self._values:
            text = text.replace(v, REDACTED)
        for shape in _SHAPES:
            text = shape.sub(REDACTED, text)
        return _ASSIGNED.sub(lambda m: m.group(1) + REDACTED, text)


def sanitize(text: str, redactor: Redactor) -> str:
    """Plain, safe text: no escape sequences, no control characters, no secrets, no line longer than MAX_LINE."""
    text = _CONTROL.sub("", _ANSI.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
    text = redactor.clean(text)
    return "\n".join(line if len(line) <= MAX_LINE else line[: MAX_LINE - 1] + "…" for line in text.split("\n"))


def typed(text: str) -> str:
    """A typed line as it is stored: the text of `/answer` and `/ask` is not kept."""
    m = _PRIVATE_TYPED.match(text)
    return f"/{m.group(1).lower()} (text not stored)" if m else text


def _utc(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _stamp(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


class Transcript:
    """The open transcript of the running shell. All methods are safe to call from the main thread; none raises."""

    def __init__(self, path: Path, redactor: Redactor, records: int = 0) -> None:
        self.path, self._redactor, self._records = path, redactor, records
        self._private = 0
        self.broken = False

    @classmethod
    def start(cls, root: Path, repo: str | None, env: Mapping[str, str] | None = None, now: datetime | None = None,
              pid: int | None = None) -> "Transcript | None":  # fmt: skip
        """A new transcript file with its header, after pruning old ones. None when the folder cannot be written."""
        when = _utc(now)
        try:
            root.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(root, 0o700)
            prune(root, now=when)
            header = {"kind": "header", "v": VERSION, "started": when.isoformat(timespec="seconds"), "repo": repo}
            seq = len(list(root.glob(f"{_stamp(when)}-*.jsonl")))  # several transcripts can start in one second (a /repo switch)
            while True:
                path = root / f"{_stamp(when)}-{seq:03d}-{pid if pid is not None else os.getpid()}.jsonl"
                try:
                    f = open(path, "x", encoding="utf-8", newline="\n")  # never overwrite another transcript
                except FileExistsError:
                    seq += 1
                    continue
                with f:
                    f.write(json.dumps(header) + "\n")
                break
            if os.name != "nt":
                os.chmod(path, 0o600)
        except OSError:
            return None
        return cls(path, Redactor(env))

    # ---- writing ----
    def _append(self, record: dict) -> None:
        if self.broken:
            return
        try:
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._records += 1
            if self._records > COMPACT_AT:
                self._compact()
        except OSError:
            self.broken = True

    def _compact(self) -> None:
        lines = self.path.read_text(encoding="utf-8").splitlines()
        keep = [lines[0], *lines[-COMPACT_TO:]]
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text("\n".join(keep) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, self.path)
        self._records = len(keep) - 1

    def add(self, kind: str, text: str, when: datetime | None = None) -> None:
        """Record `text` as `echo` (a typed line) or `out` (printed text). Nothing is recorded inside `private()`."""
        if self._private or kind not in ("echo", "out", "mark"):
            return
        clean = sanitize(typed(text) if kind == "echo" else text, self._redactor)
        if kind == "out":
            clean = clean.rstrip("\n")
        if clean.strip() or kind == "echo":
            self._append({"t": _utc(when).isoformat(timespec="seconds"), "kind": kind, "text": clean})

    def run(self, run_id: str | None) -> None:
        """The current run changed; the last one recorded is the one `--continue` makes current again."""
        if run_id and not self._private:
            self._append({"kind": "run", "id": sanitize(run_id, self._redactor)})

    @contextmanager
    def private(self, placeholder: str) -> Iterator[None]:
        """Nothing printed inside is recorded; one placeholder line stands in for it (a diff, a plan)."""
        if not self._private:
            self.add("out", placeholder)
        self._private += 1
        try:
            yield
        finally:
            self._private -= 1

    def close(self) -> None:
        """Remove the file when the session recorded nothing, so an empty session never pushes out a real one."""
        try:
            if _has_content(self.path) is False:
                self.path.unlink(missing_ok=True)
        except OSError:
            pass


# ---- reading ----


@dataclass(frozen=True)
class Saved:
    path: Path
    repo: str | None
    started: datetime
    run_id: str | None = None
    lines: list[tuple[str, str]] = field(default_factory=list)  # (kind, text) for echo, out and mark, in order


def _records(path: Path) -> Iterator[dict]:
    """Every readable record after the header; a damaged line is skipped, an unreadable file is empty."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            next(f, None)
            for raw in f:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def read_header(path: Path) -> dict | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = json.loads(f.readline())
    except (OSError, ValueError):
        return None
    return head if isinstance(head, dict) and head.get("kind") == "header" and head.get("v") == VERSION else None


def _has_content(path: Path) -> bool:
    return any(r.get("kind") in ("echo", "out") for r in _records(path))


def newest(root: Path, repo: str | None, skip: Path | None = None) -> Path | None:
    """The newest transcript with something in it: of `repo` when one is given, else of any repo."""
    try:
        files = sorted(root.glob("*.jsonl"), reverse=True)  # the names start with the UTC start time
    except OSError:
        return None
    for path in files:
        if skip is not None and path == skip:
            continue
        head = read_header(path)
        if head is None or (repo is not None and head.get("repo") != repo):
            continue
        if _has_content(path):
            return path
    return None


def load(path: Path, count: int = REPLAY_LINES) -> Saved | None:
    head = read_header(path)
    if head is None:
        return None
    try:
        started = datetime.fromisoformat(str(head.get("started")))
    except ValueError:
        started = datetime.fromtimestamp(0, timezone.utc)
    lines: list[tuple[str, str]] = []
    run_id: str | None = None
    for rec in _records(path):
        kind, text = rec.get("kind"), rec.get("text")
        if kind == "run" and isinstance(rec.get("id"), str):
            run_id = rec["id"]
        elif kind in ("echo", "mark") and isinstance(text, str):
            lines.append((kind, text))
        elif kind == "out" and isinstance(text, str):
            lines += [("out", part) for part in text.split("\n")]
    repo = head.get("repo")
    return Saved(path, repo if isinstance(repo, str) else None, started, run_id, lines[-count:] if count else [])


def prune(root: Path, keep_per_repo: int = KEEP_PER_REPO, max_age_days: int = MAX_AGE_DAYS, now: datetime | None = None) -> None:
    """Delete transcripts beyond the newest `keep_per_repo` of each repo, and any older than `max_age_days`."""
    cutoff = _utc(now) - timedelta(days=max_age_days)
    seen: dict[str | None, int] = {}
    try:
        files = sorted(root.glob("*.jsonl"), reverse=True)
    except OSError:
        return
    for path in files:
        head = read_header(path)
        try:
            if head is None:
                continue  # not ours: leave it alone
            repo = head.get("repo") if isinstance(head.get("repo"), str) else None
            seen[repo] = seen.get(repo, 0) + 1
            started = datetime.fromisoformat(str(head.get("started")))
            if seen[repo] > keep_per_repo or started < cutoff:
                path.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue
