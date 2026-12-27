"""How orch starts and stops git: hidden, never asking, and ended with its children after a Ctrl-C. Real git in a temporary repo."""

import os
import subprocess
import sys
import threading
import time

import pytest
from git_helpers import git, make_repo

from orch import gitproc, workspace
from orch.gitproc import GitStopped, run_git
from orch.sandbox import process_alive
from orch.workspace import WorkspaceError

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="consoles and jobs are a Windows thing")


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "proj")


def slow_git(tmp_path, seconds=60, locks="") -> tuple[tuple[str, ...], object]:
    """The arguments of a git command that writes the pid of a child of its own and then waits; `locks`: a lock file it makes first."""
    pidfile, script = tmp_path / "pid", tmp_path / "slow.py"
    script.write_text(
        "import os, pathlib, sys, time\n" + (f"pathlib.Path({str(locks)!r}).write_text('')\n" if locks else "") +
        f"p = pathlib.Path({str(pidfile)!r}); p.with_suffix('.t').write_text(str(os.getpid())); os.replace(p.with_suffix('.t'), p)\n"
        f"time.sleep({seconds})\n", encoding="utf-8")  # fmt: skip
    command = f"!'{sys.executable.replace(os.sep, '/')}' '{script.as_posix()}'"
    return ("-c", f"alias.slow={command}", "slow"), pidfile


def wait_pid(pidfile) -> int:
    end = time.monotonic() + 20
    while not pidfile.exists() and time.monotonic() < end:
        time.sleep(0.02)
    pid = int(pidfile.read_text())
    assert process_alive(pid)
    return pid


def gone(pid: int) -> bool:
    end = time.monotonic() + 5
    while process_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not process_alive(pid)


def in_thread(fn):
    """Run `fn` on a thread; returns the thread and the list its result or exception goes to."""
    got = []

    def work():
        try:
            got.append(fn())
        except BaseException as e:  # noqa: BLE001 - the exception is the result
            got.append(e)

    t = threading.Thread(target=work)
    t.start()
    return t, got


def test_git_is_started_hidden_with_no_input_and_no_prompts(repo, monkeypatch):
    seen = []
    real = subprocess.Popen

    def recording(*args, **kw):
        seen.append(kw)
        return real(*args, **kw)

    monkeypatch.setattr(subprocess, "Popen", recording)
    monkeypatch.setenv("SSH_ASKPASS", "my-window")
    assert workspace.git(repo, "rev-parse", "HEAD").stdout.strip()
    (kw,) = seen
    assert kw["stdin"] == subprocess.DEVNULL
    if sys.platform == "win32":
        assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
    e = kw["env"]
    assert e["GIT_TERMINAL_PROMPT"] == "0" and e["GCM_INTERACTIVE"] == "never" and e["SSH_ASKPASS_REQUIRE"] == "force"
    assert e["SSH_ASKPASS"] == "my-window"  # a window of yours still works


def test_a_password_question_fails_fast_with_gits_own_message(repo, monkeypatch):
    monkeypatch.delenv("SSH_ASKPASS", raising=False)
    ask = "!echo 'protocol=https' > ask; echo 'host=example.invalid' >> ask; git -c credential.helper= credential fill < ask"
    t0 = time.monotonic()
    with pytest.raises(WorkspaceError, match="terminal prompts disabled|could not read Username|unable to read askpass"):
        workspace.git(repo, "-c", f"alias.ask={ask}", "ask")
    assert time.monotonic() - t0 < 20


def test_an_ssh_passphrase_question_fails_fast(repo, tmp_path, monkeypatch):
    """`git commit` that signs with a locked SSH key: ssh-keygen asks for the passphrase, and nobody can answer."""
    monkeypatch.delenv("SSH_ASKPASS", raising=False)
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    key = tmp_path / "key"
    made = subprocess.run(["git", "-c", f"alias.k=!ssh-keygen -q -t ed25519 -N locked -f '{key.as_posix()}'", "k"], cwd=repo, capture_output=True)
    if made.returncode != 0:
        pytest.skip("this git has no ssh-keygen")
    for name, value in (("gpg.format", "ssh"), ("user.signingkey", key.as_posix()), ("commit.gpgsign", "true")):
        git(repo, "config", name, value)
    wt = workspace.create(repo, "proj", "run1")
    (wt.path / "a.py").write_text("a\n", encoding="utf-8")
    t0 = time.monotonic()
    with pytest.raises(WorkspaceError, match="commit --allow-empty .* failed .*incorrect passphrase"):
        workspace.commit_step(wt.path, "s1", "A")
    assert time.monotonic() - t0 < 30 and gitproc.running() == 0


def test_a_signing_program_that_hangs_ends_at_the_limit_and_the_message_names_signing(repo, tmp_path, monkeypatch):
    script, pidfile = tmp_path / "sign.py", tmp_path / "signpid"
    script.write_text(f"import os, pathlib, time; pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); time.sleep(60)", encoding="utf-8")
    wrapper = tmp_path / "sign.sh"
    wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable.replace(os.sep, '/')}' '{script.as_posix()}'\n", encoding="utf-8", newline="\n")
    wrapper.chmod(0o755)
    git(repo, "config", "gpg.program", wrapper.as_posix())
    git(repo, "config", "commit.gpgsign", "true")
    monkeypatch.setattr(workspace, "COMMIT_LIMIT_S", 3.0)
    wt = workspace.create(repo, "proj", "run1")
    with pytest.raises(WorkspaceError, match=r"git commit did not finish in 3 s and was stopped.*signing"):
        workspace.commit_step(wt.path, "s1", "A")
    assert gone(int(pidfile.read_text())) and gitproc.running() == 0


@windows_only
def test_hurry_gives_git_its_grace_then_ends_it_and_its_child(repo, tmp_path):
    args, pidfile = slow_git(tmp_path)
    t, got = in_thread(lambda: run_git(repo, *args))
    pid = wait_pid(pidfile)
    t0 = time.monotonic()
    assert gitproc.hurry(1.0) == 1
    assert time.monotonic() - t0 < 0.2  # the key handler never waits for git
    t.join(15)
    took = time.monotonic() - t0
    assert isinstance(got[0], GitStopped) and str(got[0]) == "git slow was stopped by Ctrl-C"
    assert took >= 0.9 and gone(pid) and gitproc.running() == 0


def test_a_git_that_finishes_within_the_grace_is_left_alone(repo, tmp_path):
    args, pidfile = slow_git(tmp_path, seconds=0.5)
    t, got = in_thread(lambda: run_git(repo, *args))
    wait_pid(pidfile)
    gitproc.hurry()
    t.join(15)
    assert got[0][0] == 0


def test_a_lock_that_was_left_is_named_and_not_deleted(repo, tmp_path):
    lock = repo / ".git" / "index.lock"
    args, pidfile = slow_git(tmp_path, locks=lock)
    t, got = in_thread(lambda: run_git(repo, *args))
    wait_pid(pidfile)
    gitproc.hurry(0.1)
    t.join(15)
    assert str(lock.resolve()) in str(got[0]) and "delete that file" in str(got[0]) and lock.exists()


def test_a_ctrl_c_on_the_thread_that_runs_git_ends_it_too(repo, tmp_path, monkeypatch):
    args, pidfile = slow_git(tmp_path)
    monkeypatch.setattr(gitproc, "GIT_GRACE_S", 0.3)
    real, pids = subprocess.Popen.communicate, []

    def pressed(self, *a, **k):
        pids.append(wait_pid(pidfile))
        monkeypatch.setattr(subprocess.Popen, "communicate", real)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", pressed)
    with pytest.raises(GitStopped):
        run_git(repo, *args)
    assert gone(pids[0]) and gitproc.running() == 0


def test_hurry_with_no_git_running_does_nothing():
    assert gitproc.hurry() == 0
