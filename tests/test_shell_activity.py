"""Live tool-call lines and the shimmering status row in the shell."""

import json
import threading
import time

import pytest

from orch import events as ev
from orch.adapters.base import AgentRequest, AgentStreamEvent
from orch.adapters.stream import StreamListener
from orch.shell.console import ShellConsole
from orch.shell.controller import Job, RunController
from orch.shell.toolbar import Activity, ToolbarData, status_row
from orch.theme import Theme
from shell_golden import check
from shell_helpers import no_real_cli, rig  # noqa: F401

PLAIN = Theme("dark", color=False, ascii_=True)
UNICODE = Theme("dark", color=False)
WIDTHS = {"full": 110, "compact": 80, "minimal": 45}
CALLS = [("Read", "src/practice/text.py"), ("Edit", "src/practice/text.py"), ("Bash", "orch-test")]
DATA = ToolbarData(repo="demo", run_id="20261207T1556-fix", run_status="executing", tokens_5h=1200)
BASE = dict(role="builder", phase="building s2", started=100.0, step=2, of=3, step_id="s2")
STREAMING = Activity(**BASE, verb="forging", latest="Bash orch-test")
HOSTILE = "a\x1b]0;pwned\x07\x1b[2J\rb\x9bc\nd.py"


class Kept:
    """Stands in for the transcript."""

    def __init__(self):
        self.lines = []

    def add(self, kind, text):
        self.lines.append(text)


def console_at(width, theme=PLAIN, transcript=None):
    out: list[str] = []
    return ShellConsole(lambda: theme, write=out.append, width=width, clear=lambda: out.clear(), transcript=transcript), out


def row(activity, width, reduced=False, now=183.0, theme=PLAIN):
    return "".join(t for _, t in status_row(DATA, activity, theme, width, now, reduced)).rstrip()


def tool(name, target):
    return AgentStreamEvent("tool_use", tool=name, target=target)


class Running:
    """A job that stays alive while the test emits through its context and pumps."""

    def __init__(self, tmp_path, label="run", width=110):
        self.kept = Kept()
        r = rig(tmp_path)
        self.shell = r.shell
        self.console, self.out = console_at(width, transcript=lambda: self.kept)
        self.controller = RunController(self.console, self.shell)
        ready, self._release = threading.Event(), threading.Event()

        def work(ctx):
            self.ctx = ctx
            ready.set()
            self._release.wait(10)

        self.controller.start(Job(label, work))
        assert ready.wait(5)

    @property
    def said(self):
        return "".join(self.out)

    def pump(self):
        self.controller.pump()
        return self.shell.activity

    def end(self):
        self._release.set()
        deadline = time.monotonic() + 5
        while self.controller.job is not None and time.monotonic() < deadline:
            self.controller.wait(0.05)
            self.controller.pump()
        assert self.controller.job is None


def step_started(sid="s2"):
    meta = {"steps": {"s1": {}, "s2": {}, "s3": {}}}
    return ev.StepStarted(seq=1, run_id="r1", meta=meta, step_id=sid, title="Keep digits", phase="build")


# ---- how a line looks ----


@pytest.mark.parametrize("layout", WIDTHS)
def test_activity_line_goldens(layout, tmp_path):
    console, out = console_at(WIDTHS[layout])
    for name, target in CALLS:
        console.activity("builder", name, target)
    console.activity("builder", "Bash", "orch-test", more=5)
    check(f"activity_{layout}", "".join(out), tmp_path)


def test_the_layouts_say_what_they_should():
    for width, wanted in ((110, "  ◆ Maxwell ▸ Edit src/practice/text.py"), (80, "  ◆ Maxwell ▸ Edit src/practice/text.py"),
                          (45, "  ◆ Edit text.py")):  # fmt: skip
        console, out = console_at(width, UNICODE)
        console.activity("builder", "Edit", "src/practice/text.py")
        assert "".join(out) == wanted + "\n"
    console, out = console_at(110, PLAIN)
    console.activity("reviewer", "Read", "diff.patch")
    console.activity("ask", "Read", "pyproject.toml")
    assert out == ["  < Loschmidt > Read diff.patch\n", "  @ ask > Read pyproject.toml\n"]


def test_a_long_target_is_cut_on_the_side_that_matters_less():
    console, out = console_at(60)
    console.activity("builder", "Read", "very/" * 20 + "name.py")
    console.activity("builder", "Bash", "pytest " + "-k thing " * 20)
    path, command = out
    assert path.rstrip("\n").endswith("very/name.py") and "Read ..." in path
    assert "Bash pytest -k thing" in command and command.rstrip("\n").endswith("...")
    assert all(line.count("\n") == 1 and len(line.rstrip("\n")) <= 60 for line in out) and "".join(out).isascii()


def test_control_characters_never_reach_a_line_or_the_status_row():
    console, out = console_at(110)
    console.activity("builder", "Read" + HOSTILE, HOSTILE)
    text = "".join(out) + row(Activity(**BASE, verb="forging", latest=HOSTILE), 110)
    assert not any(c in text for c in "\x1b\x07\r\x9b") and "".join(out).count("\n") == 1


def test_a_repaint_draws_the_lines_again_for_the_new_width():
    console, out = console_at(110)
    console.activity("builder", "Edit", "src/practice/text.py")
    console._width = 45
    console.repaint(20)
    assert out == ["  # Edit text.py\n"]


# ---- the status row ----


@pytest.mark.parametrize("layout", WIDTHS)
def test_streaming_status_row_goldens(layout, tmp_path):
    text = row(STREAMING, WIDTHS[layout])
    assert len(text) <= WIDTHS[layout]
    check(f"status_{layout}_streaming", text + "\n", tmp_path)


def test_the_streaming_row_says_what_each_width_has_room_for():
    full, compact, minimal = (row(STREAMING, w) for w in WIDTHS.values())
    assert "Maxwell forging s2" in full and "Bash orch-test" in full and "2/3" in full and "Esc stop" in full
    assert "Maxwell forging s2" in compact and "Bash" not in compact and "repo demo" in compact
    assert "2/3 1:23" in minimal and "Maxwell" not in minimal and "forging" not in minimal


def test_a_long_latest_call_never_costs_the_stop_hint_or_the_repo():
    long = Activity(**BASE, verb="forging", latest="Bash " + "x" * 300)
    for width in (99, 100, 110, 140):
        text = row(long, width)
        assert "Esc stop" in text and "repo demo" in text and len(text) <= width


def test_the_crest_moves_and_reduced_motion_holds_still():
    colour = Theme("dark", color=True)

    def fragments(now, reduced):
        return status_row(DATA, STREAMING, colour, 110, now, reduced)

    assert fragments(183.0, False) != fragments(183.5, False)
    assert any("bold" in style and piece in "forging s2" for style, piece in fragments(183.0, False))
    assert fragments(183.0, True) == fragments(183.4, True)
    still = [piece for style, piece in fragments(183.0, True) if piece == "forging s2"]
    assert still == ["forging s2"]
    assert "@ Maxwell" in row(STREAMING, 110, reduced=True)


# ---- through the controller ----


def test_the_row_follows_the_demon_and_its_newest_call(tmp_path):
    run = Running(tmp_path)
    assert (run.shell.activity.role, run.shell.activity.verb) == ("planner", "charting")
    scout, planner = run.ctx.activity("scout", "r1"), run.ctx.activity("planner", "r1")
    scout(tool("Glob", "**/*.py"))
    now = run.pump()
    assert (now.role, now.verb, now.latest) == ("scout", "surveying", "Glob **/*.py")
    planner(tool("Read", "pyproject.toml"))
    now = run.pump()
    assert (now.role, now.verb, now.latest) == ("planner", "charting", "Read pyproject.toml")
    run.ctx.on_event(step_started())
    now = run.pump()
    assert (now.role, now.verb, now.latest, now.step_id) == ("builder", "forging", "", "s2")
    run.end()


def test_an_ask_job_shows_its_calls_without_a_verb(tmp_path):
    run = Running(tmp_path, label="ask")
    run.ctx.activity("ask", "")(tool("Read", "a.py"))
    now = run.pump()
    assert (now.verb, now.latest) == ("", "Read a.py") and "ask > Read a.py" in run.said
    run.end()


def test_every_tool_call_gets_a_line_at_normal_rates(tmp_path):
    run = Running(tmp_path)
    listener = run.ctx.activity("planner", "r1")
    for i in range(15):
        listener(tool("Read", f"file_{i}.py"))
    listener.flush()
    run.pump()
    assert [f"Read file_{i}.py" in run.said for i in range(15)] == [True] * 15
    assert run.said.count("Laplace > Read") == 15 and "more" not in run.said
    run.end()


def test_a_burst_shows_its_first_calls_and_one_plus_n_more_line(tmp_path):
    run = Running(tmp_path)
    listener = run.ctx.activity("planner", "r1")
    for i in range(ev.BURST_LINES + 7):
        listener(tool("Read", f"file_{i}.py"))
    now = run.pump()
    assert now.latest == f"Read file_{ev.BURST_LINES + 6}.py"  # the status row follows the quiet calls too
    listener.flush()
    run.pump()
    assert run.said.count("Laplace > Read") == ev.BURST_LINES and run.said.count("Laplace > +7 more") == 1
    assert f"file_{ev.BURST_LINES}.py" not in run.said
    run.end()


def test_activity_blocks_are_tagged_and_never_recorded(tmp_path):
    run = Running(tmp_path)
    run.ctx.activity("planner", "r1")(tool("Read", "TARGET.py"))
    run.pump()
    (block,) = [b for b in run.console.log.blocks if b.kind == "activity"]
    assert (block.role, block.run_id, block.call_id, block.recorded) == ("planner", "r1", -1, False)
    run.end()
    assert "TARGET.py" in run.said and not any("TARGET.py" in line for line in run.kept.lines)


# ---- nothing but tool calls gets through ----


def text_block(text):
    return {"type": "text", "text": text}


def use(name, **given):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": given}]}}


CLAUDE = [
    {"type": "system", "subtype": "init"},
    {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "SENTINEL-THINKING"}, text_block("SENTINEL-WORDS")]}},
    use("Read", file_path="read_me.py"),
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "SENTINEL-TOOL-RESULT"}]}},
    use("Edit", file_path="edit_me.py", old_string="SENTINEL-OLD", new_string="SENTINEL-NEW"),
    use("Write", file_path="write_me.py", content="SENTINEL-CONTENT"),
    use("StructuredOutput", goal="SENTINEL-PLAN"),
    {"type": "result", "result": "SENTINEL-FINAL", "structured_output": {"goal": "SENTINEL-PLAN"}, "usage": {}},
]
AGY = [
    {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "SENTINEL-WORDS"}},
    {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "step_index": 1, "tool_name": "read_file",
                                             "tool_info": {"parameters": {"Path": "agy_read.py"}}}},  # fmt: skip
    {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "step_index": 1, "tool_name": "read_file",
                                             "tool_info": {"output": "SENTINEL-TOOL-RESULT"}}},  # fmt: skip
    {"event": "result", "result": {"response": "SENTINEL-FINAL", "usage": {}}},
]


@pytest.mark.parametrize("agent,lines,targets", [
    ("claude", CLAUDE, ["read_me.py", "edit_me.py", "write_me.py"]),
    ("agy", AGY, ["agy_read.py"]),
])  # fmt: skip
def test_no_tool_result_agent_text_or_plan_reaches_the_screen_or_the_transcript(tmp_path, agent, lines, targets):
    run = Running(tmp_path)
    listener = run.ctx.activity("planner", "r1")
    stream = StreamListener(agent, AgentRequest(prompt="p", cwd=tmp_path, on_event=listener))
    for line in lines:
        stream.line(json.dumps(line))
    listener.flush()
    now = run.pump()
    drawn = row(now, 140) + run.said + "".join(run.console.render(*b.body) for b in run.console.log.blocks)
    run.end()
    kept = "".join(run.kept.lines)
    assert all(target in run.said for target in targets)  # the tool calls did arrive
    assert "SENTINEL" not in drawn + run.said + kept
    assert not any(target in kept for target in targets)
