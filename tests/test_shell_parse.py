"""parse_line: pure, no terminal."""

import pytest

from orch.shell.parse import Command, Empty, ParseError, Task, parse_line
from orch.shell.registry import Arg, ArgKind, Spec, index

MODEL = Arg(ArgKind.ROLE_MODEL, "role=model", repeatable=True)
SPECS = [
    Spec("run", "run a task", "/run <task...> [--scout] [--model role=m]...", "run", positionals=(Arg(ArgKind.TEXT, "task", required=True),),
         flags={"--scout": None, "--model": MODEL, "--hidden-tests": Arg(ArgKind.PATH, "dir")}, rest_text=True),
    Spec("status", "show a run", "/status [run]", "quick", aliases=("st",), positionals=(Arg(ArgKind.RUN, "run"),)),
    Spec("exit", "leave", "/exit", "session", aliases=("quit",)),
    Spec("cooldowns", "list", "/cooldowns [--clear [agent]]", "quick", positionals=(Arg(ArgKind.AGENT, "agent"),), flags={"--clear": None}),
]
REG = index(SPECS)


def cmd(text) -> Command:
    r = parse_line(text, REG)
    assert isinstance(r, Command), r
    return r


def err(text) -> str:
    r = parse_line(text, REG)
    assert isinstance(r, ParseError), r
    return r.message


def test_empty_and_blank_lines():
    assert parse_line("", REG) == Empty() and parse_line("  \n ", REG) == Empty()


def test_free_text_is_a_task_kept_verbatim():
    assert parse_line('  make "slugify" keep digits  ', REG) == Task('make "slugify" keep digits')


def test_a_name_an_alias_and_case():
    assert cmd("/status").name == "status" and cmd("/st abc").name == "status" and cmd("/STATUS").name == "status"
    assert cmd("/quit").name == "exit"


def test_positionals_and_flags():
    c = cmd("/run fix the bug --scout --model planner=sonnet --model builder=haiku")
    assert c.args == ("fix", "the", "bug") and c.text == "fix the bug"
    assert c.flag("--scout") and c.values("--model") == ("planner=sonnet", "builder=haiku")
    assert not c.flag("--hidden-tests") and c.values("--hidden-tests") == ()


def test_the_equals_form_and_flags_anywhere():
    c = cmd("/run --model=planner=opus fix --scout it")
    assert c.values("--model") == ("planner=opus",) and c.text == "fix it" and c.flag("--scout")


def test_quotes_group_and_are_removed():
    assert cmd('/run "fix the bug" now').args == ("fix the bug", "now")
    assert cmd("/run 'two words'").args == ("two words",)


def test_an_apostrophe_inside_a_word_is_left_alone():
    assert cmd("/run fix the user's login and don't break it").text == "fix the user's login and don't break it"


def test_windows_paths_keep_their_backslashes():
    c = cmd(r'/run x --hidden-tests C:\work\hidden')
    assert c.values("--hidden-tests") == (r"C:\work\hidden",)
    assert cmd(r'/run x --hidden-tests "C:\my dir\t"').values("--hidden-tests") == (r"C:\my dir\t",)


def test_last_is_an_ordinary_argument():
    assert cmd("/status @last").args == ("@last",)


def test_a_trailing_backslash_joins_the_next_line():
    assert cmd("/run fix \\\nthe bug").text == "fix the bug"


def test_double_dash_ends_the_flags():
    c = cmd("/run -- --scout is a word")
    assert c.args == ("--scout", "is", "a", "word") and not c.flag("--scout")


def test_a_bang_is_refused():
    assert "not a general shell" in err("!dir")


def test_a_lone_slash():
    assert "Type a command" in err("/")


def test_unknown_command_suggests_the_closest():
    assert err("/rnu x") == "Unknown command /rnu. Did you mean /run?"
    assert err("/zzzzzz") == "Unknown command /zzzzzz. Try /help."


def test_unknown_flag_suggests_and_shows_usage():
    m = err("/run x --scoot")
    assert m.startswith("Unknown flag --scoot. Did you mean --scout?") and "Usage: /run" in m


def test_flag_errors():
    assert "needs a value" in err("/run x --model")
    assert "needs a value" in err("/run x --model --scout")  # the next word is a known flag
    assert "takes no value" in err("/run x --scout=yes")
    assert "given twice" in err("/run x --hidden-tests a --hidden-tests b")


def test_a_missing_required_argument_names_it():
    assert "/run needs task" in err("/run --scout")


def test_too_many_arguments():
    assert "takes at most 1 argument" in err("/status a b")
    assert "takes at most 0" in err("/exit now")


def test_an_unclosed_quote():
    assert err('/run "fix it') == "A quote is not closed."


@pytest.mark.parametrize("name", ["status", "st"])
def test_duplicate_names_are_a_bug(name):
    with pytest.raises(ValueError, match="registered twice"):
        index([*SPECS, Spec(name, "", "", "quick")])
