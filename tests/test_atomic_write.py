"""Run state is written atomically: a write that dies half way leaves the old file, byte for byte, and no temporary file."""

import os
import threading

import pytest
from plan_factory import good_plan, step
from test_executor import env  # noqa: F401  (a fixture)
from test_services import CFG, _asked, planner

from orch import runs, services
from orch.config import ResolvedRepo
from orch.plan import Plan
from orch.planner import PlannerOutcome


def half_write(tmp, text):
    """A disk that fills up: some of the text is written, then the write fails."""
    tmp.write_text(text[: len(text) // 2], encoding="utf-8")
    raise OSError("disk full")


def only_tmp_files_named(folder):
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


def test_a_half_written_file_leaves_the_old_one_and_no_temp_file(tmp_path, monkeypatch):
    target = tmp_path / "meta.json"
    target.write_bytes(b'{"old": true}\n')
    monkeypatch.setattr(runs, "_write_tmp", half_write)
    with pytest.raises(OSError, match="disk full"):
        runs.atomic_write(target, "x" * 1000)
    assert target.read_bytes() == b'{"old": true}\n' and only_tmp_files_named(tmp_path) == []


def test_a_new_file_that_fails_is_not_created_at_all(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "_write_tmp", half_write)
    with pytest.raises(OSError):
        runs.atomic_write(tmp_path / "plan.json", "x" * 100)
    assert list(tmp_path.iterdir()) == []


def test_a_reader_holding_the_file_open_only_delays_the_replace(tmp_path, monkeypatch):
    target = tmp_path / "meta.json"
    target.write_text("old", encoding="utf-8")
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(runs.os, "replace", flaky)
    monkeypatch.setattr(runs, "FILE_RETRY_S", 0)
    runs.atomic_write(target, "new")
    assert target.read_text(encoding="utf-8") == "new" and len(calls) == 3 and only_tmp_files_named(tmp_path) == []


def test_a_replace_that_never_succeeds_still_cleans_up(tmp_path, monkeypatch):
    target = tmp_path / "meta.json"
    target.write_text("old", encoding="utf-8")
    monkeypatch.setattr(runs.os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError("in use")))
    monkeypatch.setattr(runs, "FILE_RETRY_S", 0)
    with pytest.raises(PermissionError):
        runs.atomic_write(target, "new")
    assert target.read_text(encoding="utf-8") == "old" and only_tmp_files_named(tmp_path) == []


def test_two_threads_writing_the_same_file_never_share_a_temp_file(tmp_path):
    target = tmp_path / "meta.json"
    errors = []

    def work(n):
        try:
            for i in range(30):
                runs.atomic_write(target, f"{n}-{i}\n" * 50)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and len(set(target.read_text(encoding="utf-8").splitlines())) == 1 and only_tmp_files_named(tmp_path) == []


def test_save_outcome_leaves_every_old_file_byte_identical_when_a_write_fails(tmp_path, monkeypatch):
    old = {"meta.json": b'{"status": "needs_input"}\n', "plan.json": b'{"old": "plan"}\n', "planner_raw.json": b'{"old": "raw"}\n'}
    for name, data in old.items():
        (tmp_path / name).write_bytes(data)
    outcome = PlannerOutcome(plan=Plan.model_validate(good_plan(steps=[step("s1")])), attempts=[])
    monkeypatch.setattr(runs, "_write_tmp", half_write)
    with pytest.raises(OSError):
        runs.save_outcome(tmp_path, outcome, {})
    assert {n: (tmp_path / n).read_bytes() for n in old} == old and only_tmp_files_named(tmp_path) == []


def test_write_meta_is_atomic_too(tmp_path, monkeypatch):
    (tmp_path / "meta.json").write_bytes(b'{"status": "executing"}\n')
    monkeypatch.setattr(runs, "_write_tmp", half_write)
    with pytest.raises(OSError):
        runs.write_meta(tmp_path, {"status": "done"})
    assert (tmp_path / "meta.json").read_bytes() == b'{"status": "executing"}\n'


def test_save_outcome_writes_the_same_files_as_before(tmp_path):
    outcome = PlannerOutcome(plan=Plan.model_validate(good_plan(steps=[step("s1")])), attempts=[])
    meta = runs.save_outcome(tmp_path, outcome, {"planner": "m"})
    assert runs.load_meta(tmp_path) == meta and meta["status"] == "planned" and runs.load_plan(tmp_path) is not None
    assert (tmp_path / "meta.json").read_text(encoding="utf-8").endswith("}\n") and only_tmp_files_named(tmp_path) == []


def test_answering_a_plan_never_leaves_a_half_written_request(env, monkeypatch):  # noqa: F811
    repo, _, _ = env
    rr, fb, run_dir = _asked(repo, [planner(good_plan(steps=[step("s1")]))])
    before = (run_dir / "request.md").read_bytes()
    real = runs._write_tmp

    def fail_request(tmp, text):
        if tmp.name.startswith("request.md"):
            return half_write(tmp, text)
        real(tmp, text)

    monkeypatch.setattr(runs, "_write_tmp", fail_request)
    with pytest.raises(OSError):
        services.answer_plan(rr, CFG(), run_dir, "sqlite", lambda name: fb)
    assert (run_dir / "request.md").read_bytes() == before and only_tmp_files_named(run_dir) == []
