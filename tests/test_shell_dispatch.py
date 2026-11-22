"""Session commands, shell.json and the repo chosen at launch. No terminal, no git, no real CLI."""

import json

import pytest

from orch.session import Session
from orch.shell.console import ShellConsole
from orch.shell.dispatch import dispatch
from orch.shell.parse import parse_line
from orch.shell.registry import COMMANDS, REGISTRY
from orch.shell.state import ShellSession
from shell_helpers import RUN_ID, make_config, make_run, make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

TWO = {"demo": "proj", "other": "proj2"}


class Rig:
    def __init__(self, session: Session):
        self.out: list[str] = []
        self.cleared = 0
        self.asked: list[str] = []
        self.shell = ShellSession(session)
        self.console = ShellConsole(lambda: session.theme, write=self.out.append, width=400, clear=self._clear)

    def _clear(self):
        self.cleared += 1

    def run(self, text: str) -> bool:
        self.out.clear()
        return dispatch(self.shell, parse_line(text, REGISTRY), self.console, lambda q: self.asked.append(q) or False)

    @property
    def said(self) -> str:
        return "".join(self.out)


def rig(tmp_path, repos=TWO, cwd=None, **kw) -> Rig:
    return Rig(make_session(tmp_path, repos, cwd=cwd, **kw))


def prefs(tmp_path) -> dict:
    return json.loads((tmp_path / "shell.json").read_text(encoding="utf-8"))


# ---- help, exit, unknown ----


def test_help_lists_every_command_and_one_command_shows_its_usage(tmp_path):
    r = rig(tmp_path)
    assert r.run("/help") is True
    assert all(f"/{s.name}" in r.said for s in COMMANDS)
    r.run("/help run")
    assert "/run <task...>" in r.said and "asks first" in r.said
    r.run("/help /quit")
    assert "leave the shell" in r.said and "also: /quit" in r.said  # an alias finds the same command
    r.run("/help nope")
    assert r.said.startswith("Error: no command /nope")


def test_exit_leaves_and_everything_else_stays(tmp_path):
    r = rig(tmp_path)
    assert r.run("/exit") is False and r.run("/quit") is False
    assert r.run("/help") is True and r.run("") is True and r.run("/nope") is True


def test_a_command_not_built_yet_says_so_and_asks_nothing(tmp_path):
    r = rig(tmp_path)
    r.run("/run fix it")
    assert "not built into the shell yet" in r.said and r.asked == []


def test_a_parse_error_is_shown_not_raised(tmp_path):
    r = rig(tmp_path)
    r.run("/run --bogus")
    assert "Unknown flag --bogus" in r.said


# ---- /repo ----


def test_repo_without_an_argument_lists_the_configured_repos(tmp_path):
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/repo")
    rows = r.said.splitlines()
    assert rows[0].startswith("* demo") and rows[1].startswith("  other")


def test_repo_switches_the_repo_the_run_and_the_prompt_label(tmp_path):
    make_run(tmp_path, "proj", status="done")
    make_run(tmp_path, "proj2", run_id="20261122T000000Z-other", status="paused")
    r = rig(tmp_path)
    r.run("/repo demo")
    assert r.shell.run_id == RUN_ID
    r.run("/repo other")
    assert r.shell.run_id == "20261122T000000Z-other" and r.shell.repo_label() == "other"
    assert r.shell.glance().run_status == "paused"
    assert prefs(tmp_path)["repo"] == "other"


def test_repo_by_path_keeps_the_resolved_path(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    r = rig(tmp_path)
    r.run(f'/repo "{tmp_path / "elsewhere"}"')
    assert r.shell.repo_label() == "elsewhere" and prefs(tmp_path)["repo"] == str(tmp_path / "elsewhere")
    r.run("/repo")
    assert "(not in config.yaml)" in r.said


def test_a_bad_repo_changes_nothing(tmp_path):
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/repo nowhere-at-all")
    assert r.said.startswith("Error:") and r.shell.repo_label() == "demo"
    assert prefs(tmp_path)["repo"] == "demo"


# ---- /use ----


def test_use_takes_a_prefix_or_last_and_the_current_run_follows(tmp_path):
    make_run(tmp_path, run_id="20261120T000000Z-a")
    make_run(tmp_path, run_id="20261121T000000Z-b")
    r = rig(tmp_path)
    r.run("/repo demo")
    assert r.shell.run_id == "20261121T000000Z-b"  # the newest at first
    r.run("/use 20261120")
    assert r.shell.run_id == "20261120T000000Z-a" and "current run: 20261120T000000Z-a" in r.said
    r.run("/use @last")
    assert r.shell.run_id == "20261121T000000Z-b"


def test_use_errors(tmp_path):
    r = rig(tmp_path)
    r.run("/repo demo")
    r.run("/use @last")
    assert r.said.startswith("Error: no runs in demo")
    make_run(tmp_path, run_id="20261120T000000Z-a")
    make_run(tmp_path, run_id="20261120T010000Z-b")
    r.run("/use 202611")
    assert "ambiguous" in r.said
    r.run("/use nope")
    assert "no run 'nope'" in r.said
    r.run("/use")
    assert "needs run" in r.said


def test_find_run_dir_defaults_to_the_current_run(tmp_path):
    d = make_run(tmp_path)
    r = rig(tmp_path)
    r.run("/repo demo")
    assert r.shell.find_run_dir(None) == d and r.shell.find_run_dir("@last") == d
    from orch.runs import RunNotFound

    with pytest.raises(RunNotFound, match="--repo"):
        r.shell.find_run_dir(None, "other")
    r.shell.run_id = None
    with pytest.raises(RunNotFound, match="no current run"):
        r.shell.find_run_dir(None)


# ---- /model ----


def test_model_sets_merges_shows_and_resets(tmp_path):
    r = rig(tmp_path)
    r.run("/model")
    assert "(override)" not in r.said and "Laplace" in r.said
    r.run("/model planner=sonnet")
    assert r.shell.session.config.roles["planner"][0].model == "sonnet" and "(override)" in r.said
    r.run("/model builder=haiku planner=opus")
    assert set(r.shell.session.overrides) == {"planner=opus", "builder=haiku"}
    assert r.said.count("(override)") == 2
    r.run("/model reset")
    assert r.shell.session.overrides == () and "cleared" in r.said


def test_a_bad_model_override_is_refused_and_the_old_ones_stay(tmp_path):
    r = rig(tmp_path)
    r.run("/model planner=sonnet")
    r.run("/model nonsense=x")
    assert r.said.startswith("Error:") and "unknown role" in r.said
    assert r.shell.session.overrides == ("planner=sonnet",)
    r.run("/model planner")
    assert "bad --model" in r.said and r.shell.session.overrides == ("planner=sonnet",)


def test_model_overrides_are_never_saved(tmp_path):
    r = rig(tmp_path)
    r.run("/model planner=sonnet")
    assert not (tmp_path / "shell.json").exists()


# ---- /theme and /ascii ----


def test_theme_changes_and_is_remembered(tmp_path):
    r = rig(tmp_path)
    r.run("/theme")
    assert r.said == "theme: dark\n"
    r.run("/theme LIGHT")
    assert r.shell.session.theme.name == "light" and prefs(tmp_path)["theme"] == "light"
    r.run("/theme purple")
    assert "unknown theme 'purple'" in r.said and r.shell.session.theme.name == "light"


def test_ascii_toggles_and_keeps_the_theme(tmp_path):
    r = rig(tmp_path)  # make_session starts with ascii on
    r.run("/ascii")
    assert r.said == "ascii: on\n"
    r.run("/theme light")
    r.run("/ascii off")
    assert r.shell.session.theme.name == "light"  # the theme survives; ascii itself then follows what the terminal can show
    r.run("/ascii on")
    assert r.shell.session.theme.ascii and r.said == "ascii: on\n"
    r.run("/ascii maybe")
    assert "say /ascii on or /ascii off" in r.said


def test_clear_only_clears_the_screen(tmp_path):
    r = rig(tmp_path)
    r.run("/clear")
    assert r.cleared == 1 and r.said == ""


# ---- the repo and theme at launch ----


def seed(tmp_path, **values):
    (tmp_path / "shell.json").write_text(json.dumps(values), encoding="utf-8")


def test_launch_inside_a_configured_repo_ignores_the_remembered_repo(tmp_path):
    seed(tmp_path, repo="other")
    (tmp_path / "proj").mkdir()
    r = rig(tmp_path, cwd=tmp_path / "proj")
    assert r.shell.repo_label() == "demo" and r.shell.glance().repo == "demo"


def test_launch_in_a_subfolder_of_a_configured_repo_counts_as_inside(tmp_path):
    seed(tmp_path, repo="other")
    sub = tmp_path / "proj" / "src" / "deep"
    sub.mkdir(parents=True)
    r = rig(tmp_path, cwd=sub)
    assert r.shell.repo_label() == "demo" and r.shell.glance().repo == "demo"


def test_launch_outside_every_configured_repo_uses_the_remembered_repo(tmp_path):
    seed(tmp_path, repo="other")
    r = rig(tmp_path, cwd=tmp_path)
    assert r.shell.repo_label() == "other" and r.shell.glance().repo == "other"


def test_launch_outside_with_nothing_remembered_uses_the_folder(tmp_path):
    r = rig(tmp_path, cwd=tmp_path)
    assert r.shell.repo_label() == tmp_path.name


def test_a_remembered_repo_that_is_gone_is_ignored(tmp_path):
    seed(tmp_path, repo=str(tmp_path / "deleted"))
    r = rig(tmp_path, cwd=tmp_path)
    assert r.shell.repo_label() == tmp_path.name


def test_the_deepest_configured_repo_wins_when_they_nest(tmp_path):
    (tmp_path / "proj" / "inner").mkdir(parents=True)
    cfg = make_config(tmp_path, {"outer": "proj", "inner": "proj/inner"})
    s = Session(config_path=cfg, cwd=tmp_path / "proj" / "inner", env={}, db_path=tmp_path / "usage.db", ascii_=True)
    assert ShellSession(s).repo_label() == "inner"


def test_a_corrupt_or_odd_prefs_file_is_ignored(tmp_path):
    for text in ("{not json", "[1, 2]", '{"repo": 5, "theme": ["x"]}'):
        (tmp_path / "shell.json").write_text(text, encoding="utf-8")
        r = rig(tmp_path, cwd=tmp_path)
        assert r.shell.repo_label() == tmp_path.name and r.shell.session.theme.name == "dark"


def test_the_remembered_theme_is_applied_unless_one_was_chosen(tmp_path):
    seed(tmp_path, theme="light")
    assert rig(tmp_path).shell.session.theme.name == "light"
    assert rig(tmp_path, theme="dark").shell.session.theme.name == "dark"  # --theme wins
    cfg = make_config(tmp_path)
    s = Session(config_path=cfg, cwd=tmp_path, env={"ORCH_THEME": "dark"}, db_path=tmp_path / "usage.db", ascii_=True)
    assert ShellSession(s).session.theme.name == "dark"  # so does ORCH_THEME
    seed(tmp_path, theme="neon")
    assert rig(tmp_path).shell.session.theme.name == "dark"


def test_remember_keeps_the_other_keys(tmp_path):
    seed(tmp_path, repo="demo", theme="light")
    r = rig(tmp_path)
    r.run("/theme dark")
    assert prefs(tmp_path) == {"repo": "demo", "theme": "dark"}
