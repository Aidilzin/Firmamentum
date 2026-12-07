"""The lines the merge, ask and sandbox-test commands print, as data (shared by the one-shot commands and the shell)."""

from types import SimpleNamespace as NS

from orch import report
from orch.adapters.base import ErrorKind


def merge(outcome, **kw):
    base = dict(outcome=outcome, branch="orch/r1", target="main", sha="abcdef123456", target_sha="0123456789ab", tests_detail="3 passed", tests_file=None)
    return NS(**{**base, **kw})


def test_merge_pass_and_already():
    assert report.merge_lines(merge("merged"), "r1", True) == [
        ("Tests on the merge result: PASS (3 passed)", False), ("Merged orch/r1 into main as abcdef12 (not pushed).", False)]
    assert report.merge_lines(merge("already"), "r1", True) == [("orch/r1 is already part of main; recorded abcdef12. No tests were run.", False)]


def test_merge_failed_names_the_file_and_the_manual_way():
    lines = report.merge_lines(merge("tests_failed", tests_detail="1 failed", tests_file="C:/out.txt"), "r1", True)
    assert lines[0] == ("Tests on the merge result: FAIL (1 failed)", False) and lines[2] == ("Full test output: C:/out.txt", False)
    assert "orch diff r1" in lines[3][0] and "git merge --no-ff orch/r1" in lines[3][0] and report.MERGE_EXIT["tests_failed"] == 1


def test_merge_cannot_run_is_an_error_line_and_cancelled_too():
    assert report.merge_lines(merge("cannot_run", tests_detail="docker is not running"), "r1", True) == [
        ("SANDBOX ERROR: docker is not running. Nothing was merged.", True)]
    assert report.merge_lines(merge("cannot_run", tests_detail="no tests."), "r1", False)[0][0].startswith("Tests on the merge result: could not run: no tests.")
    assert report.merge_lines(merge("cancelled"), "r1", True) == [("Stopped by you. Nothing was merged; main is still at 01234567.", True)]
    assert (report.MERGE_EXIT["cannot_run"], report.MERGE_EXIT["cancelled"]) == (2, 130)


def test_ask_lines_have_the_reply_a_footer_and_the_error():
    ok = NS(text="PONG", agent="claude", model="sonnet", duration_ms=1500, total_tokens=15, ok=True, error_kind=ErrorKind.OK)
    assert report.ask_lines(ok) == [("PONG", False), ("[claude | sonnet | 1.5s | 15 tokens]", False)]
    bad = NS(**{**ok.__dict__, "ok": False, "error_kind": ErrorKind.TIMEOUT, "model": None})
    assert report.ask_lines(bad)[-1] == (f"Error: {ErrorKind.TIMEOUT.value}", True) and "default" in report.ask_lines(bad)[1][0]


def test_sandbox_test_lines_order_and_error_flags():
    run = NS(stdout="out\n", stderr="warn\n")
    res = NS(run=run, blocked=[("net", "refused")], message="PASS", verdict="pass")
    assert report.sandbox_test_lines(res) == [("out", False), ("warn", True), ("  blocked (net): refused", False), ("PASS", False)]
    assert report.sandbox_test_lines(NS(run=NS(stdout="", stderr=" "), blocked=[], message="boom", verdict="error")) == [("boom", True)]
