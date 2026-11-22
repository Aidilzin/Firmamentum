"""report.py and the read-only service functions the shell shares with the one-shot commands."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from orch import budget, report, services
from orch.config import ResolvedRepo


def target(path):
    return ResolvedRepo(name="demo", path=path, test_command="pytest -q")


def make_run(path, run_id="20261121T155612Z-x", meta=None, plan=None):
    d = path / ".orch" / "runs" / run_id
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps(meta or {"status": "planned", "created": "2026-11-21T15:56:12"}), encoding="utf-8")
    return d


def test_status_lines_pass_each_next_action_through_next_line(tmp_path):
    meta = {"status": "awaiting_approval", "steps": {"s1": {"status": "awaiting_approval", "stage": "x", "rule": "protected", "title": "t"}}}
    d = make_run(tmp_path, meta=meta)
    seen = []
    lines = report.status_lines(d, "demo", next_line=lambda a: seen.append(a) or f"<{a.kind} {a.step}>")
    assert [a.kind for a in seen] == ["approve"]
    assert lines[-2:] == ["Needs from you:", "  <approve s1>"]
    default = report.status_lines(d, "demo")
    assert default[-1].startswith("  orch approve ") and "--step s1 --repo demo" in default[-1]


def test_runs_lines(tmp_path):
    make_run(tmp_path)
    rows = report.runs_lines(services.run_list(target(tmp_path)))
    assert len(rows) == 1 and rows[0].startswith("20261121T155612Z-x") and "planned" in rows[0] and "2026-11-21 15:56:12" in rows[0]
    assert report.runs_lines([]) == ["(no runs)"]


def test_stored_plan_returns_the_folder_and_none_without_a_plan(tmp_path):
    d = make_run(tmp_path)
    assert services.stored_plan(target(tmp_path), "20261121T15") == (d, None)  # a unique prefix is enough
    with pytest.raises(services.ServiceError, match="no run 'nope'"):
        services.stored_plan(target(tmp_path), "nope")


def test_parse_window():
    assert services.parse_window("5h") == timedelta(hours=5)
    assert services.parse_window(" 30M ") == timedelta(minutes=30)
    for bad in ("0h", "h", "5x", "-1d", ""):
        with pytest.raises(ValueError, match="bad --window"):
            services.parse_window(bad)


def test_usage_lines_and_report(tmp_path):
    db = tmp_path / "u.db"
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    rep = services.usage_report(since, db)
    assert rep.agents == [] and rep.models == [] and rep.cancelled == 0
    assert report.usage_lines("5h", [], 0)[-1] == "(no calls logged)"
    rows = [budget.ModelSummary("claude", "sonnet", 3, 4500, 1)]
    lines = report.usage_lines("5h", rows, 2)
    assert lines[0] == "Usage, last 5h" and "sonnet" in lines[2] and "4500" in lines[2]
    assert lines[-1] == "2 call(s) cancelled, tokens unknown (counted as 0)"


def test_cooldown_lines_list_and_clear(tmp_path):
    db = tmp_path / "u.db"
    assert report.cooldown_lines(services.cooldown_list(db)) == ["(no active cooldowns)"]
    budget.record_cooldown("claude", "sonnet", datetime.now(timezone.utc) + timedelta(hours=1), "limit", db_path=db)
    lines = report.cooldown_lines(services.cooldown_list(db))
    assert len(lines) == 1 and lines[0].startswith("claude:sonnet") and "'limit'" in lines[0]
    assert services.cooldown_clear("claude", db) == 1
    assert services.cooldown_list(db) == []


def test_version_info_names(monkeypatch):
    monkeypatch.setattr(services.versions, "orch_version", lambda: "9.9")
    monkeypatch.setattr(services.versions, "cli_version", lambda name, *a: f"{name}-v")
    assert services.version_info() == [("orch", "9.9"), ("claude", "claude-v"), ("agy", "agy-v")]
