"""The transcript store: file layout, what is never stored, finding the newest one per repo, trimming. Plain files in tmp_path."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from orch.shell import transcript as tr
from orch.shell.transcript import Redactor, Transcript

T0 = datetime(2026, 11, 26, 10, 15, 2, tzinfo=timezone.utc)


def start(tmp_path, repo="demo", when=T0, pid=1, env=None):
    t = Transcript.start(tmp_path / tr.DIR_NAME, repo, env or {}, when, pid)
    assert t is not None
    return t


def lines_of(t):
    return [json.loads(x) for x in t.path.read_text(encoding="utf-8").splitlines()]


# ---- layout ----


def test_the_first_line_names_the_repo_and_the_rest_are_records(tmp_path):
    t = start(tmp_path)
    t.add("echo", "/status", T0)
    t.add("out", "no runs\nsecond line", T0)
    t.run("20261126T101500Z-x")
    t.add("mark", "resumed", T0)
    rows = lines_of(t)
    assert rows[0] == {"kind": "header", "v": 1, "started": "2026-11-26T10:15:02+00:00", "repo": "demo"}
    assert rows[1] == {"t": "2026-11-26T10:15:02+00:00", "kind": "echo", "text": "/status"}
    assert rows[2]["kind"] == "out" and rows[2]["text"] == "no runs\nsecond line"
    assert rows[3] == {"kind": "run", "id": "20261126T101500Z-x"}
    assert t.path.name == "20261126T101502Z-000-1.jsonl" and t.path.parent == tmp_path / "transcripts"


def test_transcripts_started_in_the_same_second_never_overwrite_each_other_and_sort_oldest_first(tmp_path):
    made = [start(tmp_path, f"r{i}", T0, 7) for i in range(3)]
    for t in made:
        t.add("echo", t.path.name, T0)
    assert len({t.path for t in made}) == 3 and sorted(t.path.name for t in made) == [t.path.name for t in made]
    assert [lines_of(t)[0]["repo"] for t in made] == ["r0", "r1", "r2"]


def test_the_repo_can_be_a_folder_path_or_none(tmp_path):
    assert lines_of(start(tmp_path, repo=r"C:\work\x"))[0]["repo"] == r"C:\work\x"
    assert lines_of(start(tmp_path, repo=None, pid=2))[0]["repo"] is None


# ---- what is never stored ----


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "github_pat_11ABCDEFG0abcdefghijklmnop",
        "Bearer abcdefghijklmnopqrstuvwxyz012345",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r",
        "AKIAIOSFODNN7EXAMPLE",
        "AIzaSyA-abcdefghijklmnopqrstuvwxyz012345",
        "ya29.a0AfH6SMBabcdefghijklmnopqrstuvwxyz",
        "1//0gAbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
        "-----BEGIN RSA PRIVATE KEY-----",
    ],
)
def test_token_shaped_strings_are_blanked(tmp_path, secret):
    t = start(tmp_path)
    t.add("out", f"header: {secret} end", T0)
    t.add("echo", f"/run use {secret} please", T0)
    body = t.path.read_text(encoding="utf-8")
    assert secret not in body and "[redacted]" in body


def test_assigned_secrets_are_blanked_but_ordinary_words_are_not(tmp_path):
    t = start(tmp_path)
    t.add("out", "password=hunter22 token: abcd1234 api_key=zzzzzz12 the token count is 5", T0)
    text = lines_of(t)[1]["text"]
    assert "hunter22" not in text and "abcd1234" not in text and "zzzzzz12" not in text
    assert "the token count is 5" in text


def test_the_values_of_credential_like_environment_variables_are_blanked(tmp_path):
    env = {"ANTHROPIC_API_KEY": "plain-value-123", "ANTHROPIC_BASE_URL": "https://proxy.example/x", "MY_SERVICE_TOKEN": "tok-value-9",
           "GIT_AUTHOR_NAME": "Everine Doe", "PATH": r"C:\Windows\System32", "SESSIONNAME": "Console", "SHORT_SECRET": "ab"}  # fmt: skip
    t = start(tmp_path, env=env)
    t.add("out", "key plain-value-123 url https://proxy.example/x tok-value-9 Everine Doe Console ab", T0)
    out = lines_of(t)[1]["text"]
    for gone in ("plain-value-123", "https://proxy.example/x", "tok-value-9"):
        assert gone not in out
    assert "Everine Doe" in out and "Console" in out  # AUTHOR is not AUTH; the other names are not credentials
    assert " ab" in out  # a value under 6 characters would blank ordinary text


def test_escape_sequences_and_control_characters_are_removed(tmp_path):
    t = start(tmp_path)
    t.add("out", "\x1b[31mred\x1b[0m \x1b]0;title\x07 a\x00b\rc \x1b[2J end", T0)
    assert lines_of(t)[1]["text"] == "red  ab\nc  end"  # a lone CR is a line break, never an overwrite


def test_lines_are_cut_at_500_characters(tmp_path):
    t = start(tmp_path)
    t.add("out", "x" * 2000 + "\nshort", T0)
    first, second = lines_of(t)[1]["text"].split("\n")
    assert len(first) == tr.MAX_LINE and first.endswith("…") and second == "short"


def test_the_text_of_answer_and_ask_is_not_stored_but_run_and_plan_tasks_are(tmp_path):
    t = start(tmp_path)
    for line in ("/answer s2 the db password is blue", "  /ASK --agent claude why", "/run fix the login bug", "/plan add a flag", "/status"):
        t.add("echo", line, T0)
    assert [r["text"] for r in lines_of(t)[1:]] == ["/answer (text not stored)", "/ask (text not stored)", "/run fix the login bug", "/plan add a flag", "/status"]
    assert tr.typed("/answers are fine") == "/answers are fine"  # only the command word, not a prefix of another


def test_a_private_scope_records_one_placeholder_and_nothing_else(tmp_path):
    t = start(tmp_path)
    with t.private("(diff not stored)"):
        t.add("out", "+ password = 'x'", T0)
        t.run("20261126T101500Z-x")
        with t.private("(nested)"):
            t.add("out", "more", T0)
    t.add("out", "after", T0)
    assert [r.get("text") for r in lines_of(t)[1:]] == ["(diff not stored)", "after"]


def test_only_echo_out_and_mark_are_kinds(tmp_path):
    t = start(tmp_path)
    t.add("demon", "raw agent text", T0)
    assert len(lines_of(t)) == 1  # nothing recorded


# ---- failure and tidy-up ----


def test_a_folder_that_cannot_be_written_gives_none_and_a_broken_file_never_raises(tmp_path):
    blocker = tmp_path / "transcripts"
    blocker.write_text("a file where the folder should be")
    assert Transcript.start(blocker, "demo", {}, T0, 1) is None
    t = start(tmp_path / "ok")
    t.path.unlink()
    t.path.mkdir()  # appending to a directory fails
    t.add("out", "x", T0)
    t.add("echo", "y", T0)
    t.close()
    assert t.broken


def test_an_empty_session_leaves_no_file(tmp_path):
    t = start(tmp_path)
    t.close()
    assert not t.path.exists()
    t2 = start(tmp_path, pid=2)
    t2.add("echo", "/status", T0)
    t2.close()
    assert t2.path.exists()


def test_a_long_file_is_cut_down_to_its_header_and_the_newest_records(tmp_path):
    t = start(tmp_path)
    for i in range(tr.COMPACT_AT + 5):
        t.add("out", f"line {i}", T0)
    rows = lines_of(t)
    assert rows[0]["kind"] == "header" and len(rows) <= tr.COMPACT_TO + 1 + 5
    assert rows[-1]["text"] == f"line {tr.COMPACT_AT + 4}"


# ---- finding and reading ----


def test_newest_is_per_repo_or_global(tmp_path):
    root = tmp_path / tr.DIR_NAME
    a1 = start(tmp_path, "demo", T0, 1)
    a1.add("echo", "/a", T0)
    b = start(tmp_path, "other", T0 + timedelta(minutes=5), 2)
    b.add("echo", "/b", T0)
    a2 = start(tmp_path, "demo", T0 + timedelta(minutes=10), 3)
    a2.add("echo", "/c", T0)
    assert tr.newest(root, "demo") == a2.path and tr.newest(root, "other") == b.path
    assert tr.newest(root, None) == a2.path  # outside every repo: the newest of all
    assert tr.newest(root, "nothing") is None
    assert tr.newest(root, "demo", skip=a2.path) == a1.path  # the running shell's own file is skipped


def test_empty_damaged_and_foreign_files_are_skipped(tmp_path):
    root = tmp_path / tr.DIR_NAME
    good = start(tmp_path, "demo", T0, 1)
    good.add("echo", "/a", T0)
    header_only = start(tmp_path, "demo", T0 + timedelta(minutes=1), 2)  # a newer file with nothing in it
    (root / "20261126T120000Z-9.jsonl").write_text("not json\n", encoding="utf-8")
    (root / "20261126T130000Z-9.jsonl").write_text(json.dumps({"kind": "header", "v": 99, "repo": "demo"}) + "\n", encoding="utf-8")
    assert tr.newest(root, "demo") == good.path and header_only.path.exists()


def test_load_returns_the_last_lines_the_run_and_survives_a_damaged_line(tmp_path):
    t = start(tmp_path)
    for i in range(30):
        t.add("echo", f"/c{i}", T0)
        t.add("out", f"a{i}\nb{i}", T0)
    t.run("R1")
    with open(t.path, "a", encoding="utf-8") as f:
        f.write("{broken\n")
    t.run("R2")
    saved = tr.load(t.path, 50)
    assert saved.repo == "demo" and saved.run_id == "R2" and saved.started == T0
    assert len(saved.lines) == 50 and saved.lines[-1] == ("out", "b29") and saved.lines[-2] == ("out", "a29") and saved.lines[-3] == ("echo", "/c29")
    assert tr.load(t.path, 3).lines == saved.lines[-3:]


def test_prune_keeps_the_newest_per_repo_and_drops_the_old(tmp_path):
    root = tmp_path / tr.DIR_NAME
    made = [start(tmp_path, "demo", T0 + timedelta(minutes=i), i) for i in range(7)]
    other = start(tmp_path, "other", T0, 50)
    old = start(tmp_path, "demo", T0 - timedelta(days=40), 60)
    foreign = root / "notes.jsonl"
    foreign.write_text("hello\n", encoding="utf-8")
    tr.prune(root, now=T0 + timedelta(hours=1))
    left = {p.name for p in root.glob("*.jsonl")}
    assert {m.path.name for m in made[2:]} <= left and made[0].path.name not in left and made[1].path.name not in left
    assert other.path.name in left and old.path.name not in left and "notes.jsonl" in left  # not ours: untouched


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_files_are_private_to_the_user_on_posix(tmp_path):
    t = start(tmp_path)
    assert oct(t.path.stat().st_mode & 0o777) == "0o600" and oct(t.path.parent.stat().st_mode & 0o777) == "0o700"


def test_redactor_with_no_environment_still_catches_shapes():
    assert Redactor(None).clean("x sk-ant-api03-AbCdEfGhIjKlMnOp y") == "x [redacted] y"
