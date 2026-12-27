import os

import pytest

# Tests must not inherit terminal-wrapper sizing/type (COLUMNS, LINES, TERM=dumb), colour switches (rich and typer read them)
# or git-hook variables (GIT_DIR, GIT_INDEX_FILE, etc.) from the shell that runs pytest. The hook drops the same ones.
OUTER_SHELL = ("COLUMNS", "LINES", "TERM", "NO_COLOR", "FORCE_COLOR", "PY_COLORS", "GITHUB_ACTIONS", "TTY_COMPATIBLE", "TTY_INTERACTIVE")
for _name in [k for k in os.environ if k in OUTER_SHELL or k.startswith("GIT_")]:
    os.environ.pop(_name, None)

import git_helpers
import real_cli_guard
from docker_sim import DockerSim
from orch import budget, sandbox, workspace

real_cli_guard.install()

REAL_DEFAULT_DB_PATH = budget.default_db_path


@pytest.fixture(autouse=True)
def no_real_agent_cli(tmp_path):
    """Fails a test that tried to start the real claude or agy, also when orch caught the error (real_cli_guard.py)."""
    real_cli_guard.attempts.clear()
    yield
    log = tmp_path / "real-cli.log"  # from an orch in a terminal of its own
    tried = real_cli_guard.attempts + (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])
    real_cli_guard.attempts.clear()
    if tried:
        pytest.fail("\n".join(tried), pytrace=False)


@pytest.fixture(autouse=True)
def isolated_usage_db(tmp_path, monkeypatch):
    """Never touch the real global usage.db from tests."""
    monkeypatch.setattr(budget, "default_db_path", lambda: tmp_path / "usage-test.db")


@pytest.fixture(autouse=True)
def isolated_worktree_root(tmp_path, monkeypatch):
    """Never create worktrees under the real %LOCALAPPDATA%\\orch\\wt from tests."""
    root = tmp_path / "orch-wt"
    monkeypatch.setattr(workspace, "worktree_root", lambda: root)
    return root


@pytest.fixture(autouse=True)
def fake_docker(monkeypatch):
    """Tests never start Docker: the engine probe answers "running, image present" unless a test replaces it, and the
    run / short-call seams talk to a DockerSim (tests/docker_sim.py). A test can take this fixture to inspect the sim."""
    sandbox.clear_cache()
    monkeypatch.setattr(sandbox, "docker_probe", lambda image: sandbox.ProbeResult(True, True, "sha256:fake", "0.0-test"))
    sim = DockerSim()
    monkeypatch.setattr(sandbox, "docker_run", sim.docker_run)
    monkeypatch.setattr(sandbox, "docker_call", sim.docker_call)
    yield sim
    sandbox.clear_cache()


# A test is `slow` when it makes a git repo or runs the executor: it spawns 30-70 git processes (about 45 ms each on Windows).
# `uv run pytest -q -m "not slow"` is the quick loop; the full suite still runs before every commit.
REPO_FIXTURES = {"env", "g", "started", "repo"}  # fixtures that make a git repo (directly or through test_executor.env)


def _uses_git(item) -> bool:
    if REPO_FIXTURES & set(item.fixturenames):
        return True
    ns = vars(item.module)  # a module that imports the git helpers builds repos in its own helpers and tests
    return ns.get("make_repo") is git_helpers.make_repo or ns.get("git") is git_helpers.git


# Tests that kill process trees, race threads or wait on timers. Under `-n` they all run on ONE worker (group "timing"),
# so a busy machine never squeezes them next to a whole other file; their timeouts stay as they are.
TIMING_TESTS = {
    "test_process.py": {"test_timeout_kills_process", "test_timeout_kills_grandchild", "test_interrupt_kills_the_child",
                        "test_a_child_that_asks_for_input_fails_fast", "test_cancel_reaches_a_grandchild_whose_parent_has_exited",
                        "test_what_a_plain_child_leaves_running_ends_with_the_call"},
    "test_cancel.py": {
        "test_cancel_kills_the_child_and_reports_cancelled_not_timeout", "test_cancel_kills_the_grandchild_too",
        "test_stdin_survives_the_poll_loop", "test_timeout_still_wins_when_the_token_is_never_set",
        "test_cancel_from_another_thread_while_the_agent_blocks", "test_stop_now_from_another_thread_only_cancels",
    },
    "test_shell_fullscreen.py": {"test_typing_is_fast_with_a_full_log"},
    "test_shell_pane.py": {
        "test_a_screen_is_drawn_in_a_few_milliseconds_at_the_limits",
        "test_memory_stays_under_the_limit_after_scrolling_through_everything",
    },
    "test_events.py": {
        "test_cancel_during_a_blocked_call_from_another_thread", "test_a_slow_consumer_thread_does_not_slow_the_executor",
        "test_rendering_while_events_arrive_does_not_race",
    },
    "test_process_stream.py": {
        "test_cancel_ends_a_streaming_child_and_its_grandchild", "test_timeout_ends_a_streaming_child_and_its_grandchild",
        "test_an_interrupt_while_streaming_ends_the_whole_tree", "test_third_ctrl_c_ends_the_job_even_when_taskkill_does_nothing",
        "test_a_child_that_closes_its_output_and_hangs_still_times_out", "test_a_silent_orphan_is_ended_and_the_call_succeeds",
        "test_a_chatty_orphan_cannot_hold_the_call_or_spoil_its_result",
        "test_output_already_read_is_kept_however_slowly_it_is_parsed",
        "test_the_time_limit_does_not_apply_once_the_child_has_exited", "test_what_a_child_leaves_running_is_ended_with_the_call",
        "test_a_chatty_writer_the_job_cannot_end_still_does_not_hold_the_call",
        "test_a_child_that_cannot_be_contained_never_runs", "test_an_interrupt_while_containing_leaves_nothing_running",
        "test_resume_fails_when_there_is_no_suspended_thread_to_wake",
        "test_a_containment_failure_starts_no_cooldown_and_no_fallback", "test_a_call_works_when_orch_is_already_inside_a_job",
    },
    "test_stream_parse.py": {
        "test_a_chatty_orphan_still_gives_an_ok_result", "test_a_time_limit_says_when_a_complete_result_had_arrived",
    },
    "test_shell_complete.py": {"test_the_right_arrow_accepts_the_grey_suggestion_from_history"},
    "test_gitproc.py": {
        "test_hurry_gives_git_its_grace_then_ends_it_and_its_child", "test_a_git_that_finishes_within_the_grace_is_left_alone",
        "test_a_signing_program_that_hangs_ends_at_the_limit_and_the_message_names_signing",
        "test_a_ctrl_c_on_the_thread_that_runs_git_ends_it_too",
    },
    "test_runlock.py": {
        "test_lock_held_by_another_process_dies_with_it", "test_beat_rewrites_the_heartbeat_without_losing_the_lock",
        "test_write_meta_survives_a_reader_that_holds_the_file_open",
    },
}  # fmt: skip


def _xdist_group(item) -> str:
    """`--dist loadgroup` keeps one file on one worker (what loadfile does), except the timing tests, which share one group."""
    if item.path.parent.name == "tty":
        return "tty"  # every real-terminal test runs on one worker
    module = item.path.name
    if getattr(item, "originalname", item.name) in TIMING_TESTS.get(module, ()):
        return "timing"
    return module


def pytest_collection_modifyitems(items):
    for item in items:
        if item.path.parent.name == "tty":
            item.add_marker(pytest.mark.tty)
            item.add_marker(pytest.mark.slow)  # so the quick loop (-m "not slow") skips them
        if _uses_git(item):
            item.add_marker(pytest.mark.slow)
        item.add_marker(pytest.mark.xdist_group(name=_xdist_group(item)))


@pytest.fixture
def tty(tmp_path):
    """Starts `orch` in a ConPTY (tests/tty/harness.py); skips where pywinpty or pyte is missing. Everything started is killed after."""
    pytest.importorskip("winpty", reason="the tty tests need pywinpty (Windows only)")
    pytest.importorskip("pyte")
    from harness import TtyShell

    made = []

    def start(**kw):
        shell = TtyShell(tmp_path, **kw)
        made.append(shell)
        return shell

    yield start
    for shell in made:
        shell.close()
