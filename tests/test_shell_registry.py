"""The command table: every slash flag exists on its one-shot twin, and the table is internally consistent."""

import pytest
from typer.main import get_command

from orch import cli
from orch.shell.registry import COMMANDS, REGISTRY

CLICK = get_command(cli.app)
NO_TWIN = {"stop", "use", "repo", "model", "theme", "ascii", "clear", "forget", "help", "exit"}  # shell-only commands


def options(cmd) -> set[str]:
    return {o for p in cmd.params for o in p.opts}


def twin_options(name: str) -> set[str]:
    if name == "sandbox":  # one slash command for `orch sandbox check` and `orch sandbox test`
        sub = CLICK.commands["sandbox"].commands
        return options(sub["check"]) | options(sub["test"])
    return options(CLICK.commands[name])


@pytest.mark.parametrize("spec", [s for s in COMMANDS if s.name not in NO_TWIN], ids=lambda s: s.name)
def test_every_flag_exists_on_the_one_shot_command(spec):
    missing = set(spec.flags) - twin_options(spec.name)
    assert not missing, f"/{spec.name} has {sorted(missing)} but `orch {spec.name}` does not"


def test_the_one_shot_twins_exist_for_all_but_the_shell_only_commands():
    for spec in COMMANDS:
        if spec.name not in NO_TWIN:
            assert spec.name in CLICK.commands, spec.name


@pytest.mark.parametrize("spec", COMMANDS, ids=lambda s: s.name)
def test_usage_names_the_command_and_every_flag(spec):
    assert spec.usage.startswith(f"/{spec.name}")
    assert all(flag in spec.usage for flag in spec.flags)


@pytest.mark.parametrize("spec", COMMANDS, ids=lambda s: s.name)
def test_required_arguments_come_first_and_rest_text_has_a_positional(spec):
    required = [a.required for a in spec.positionals]
    assert required == sorted(required, reverse=True)
    assert not spec.rest_text or spec.positionals


def test_kinds_are_one_of_the_three_and_names_are_unique():
    assert {s.kind for s in COMMANDS} <= {"session", "quick", "run"}
    assert len(REGISTRY) == len(COMMANDS) + sum(len(s.aliases) for s in COMMANDS)


def test_commands_that_cost_quota_ask_first():
    asks = {s.name for s in COMMANDS if s.confirm}
    assert {"run", "plan", "ask", "merge", "reject"} <= asks

