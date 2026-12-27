"""What the tty tests run inside the ConPTY: the real `orch` command with fake adapters and no Docker.

Run as `python launch.py [orch arguments]`. Never reaches a real CLI or a real container."""

import ctypes
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/: docker_sim

import real_cli_guard  # noqa: E402
from orch import cli, sandbox, versions  # noqa: E402
from orch.shell import state as shell_state  # noqa: E402
from orch.adapters.base import AgentResult, AgentStreamEvent, ErrorKind  # noqa: E402
from orch.adapters.fake import FakeAdapter  # noqa: E402
from orch.adapters.process import run_process  # noqa: E402
from docker_sim import DockerSim  # noqa: E402

real_cli_guard.install()

if sys.platform == "win32":  # a shell that starts pytest in the background makes every child ignore Ctrl-C; a terminal window does not
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)


class BlockingAdapter(FakeAdapter):
    """ORCH_TTY_FAKE=block: a call that waits until it is cancelled, as a real CLI would be killed. Starts no process."""

    def run(self, request):
        self.requests.append(request)
        if request.cancel is not None:
            request.cancel.wait(120)
        return AgentResult(agent=self._agent, ok=False, error_kind=ErrorKind.CANCELLED, text="")


class StubbornAdapter(FakeAdapter):
    """ORCH_TTY_FAKE=stubborn: a call that ignores the cancel (a hung CLI). The third Ctrl-C has to leave without it."""

    def run(self, request):
        time.sleep(120)
        return AgentResult(agent=self._agent, ok=False, error_kind=ErrorKind.CANCELLED, text="")


ASKING_PLAN = {"goal": "Add storage", "assumptions": [], "needs_input": True, "question": "Which database?", "test_command": "pytest -q", "steps": []}


class StreamingAdapter(FakeAdapter):
    """ORCH_TTY_FAKE=stream: a planner that reports a tool call every ORCH_TTY_GAP seconds until the file named by
    ORCH_TTY_GATE exists, then asks a question. It also says words of its own, which must never be shown."""

    def run(self, request):
        gate, gap = Path(os.environ["ORCH_TTY_GATE"]), float(os.environ.get("ORCH_TTY_GAP", "0.2"))
        report = request.on_event or (lambda event: None)
        report(AgentStreamEvent("assistant_text", text="SENTINEL-WORDS"))
        for i in range(100_000):
            if request.cancel is not None and request.cancel.wait(gap):
                return AgentResult(agent=self._agent, ok=False, error_kind=ErrorKind.CANCELLED, text="")
            report(AgentStreamEvent("tool_use", tool=("Read", "Edit", "Grep")[i % 3], target=f"src/file_{i}.py"))
            if gate.exists():
                break
        return AgentResult(agent=self._agent, ok=True, error_kind=ErrorKind.OK, structured=ASKING_PLAN, session_id="p", total_tokens=70)


GRABS_THE_TITLE = """
import ctypes, os, sys, time
ctypes.windll.kernel32.SetConsoleTitleW("HIJACKED by the API")
time.sleep(0.3)
with open("CONOUT$", "w") as console:
    console.write("\\x1b]0;HIJACKED by an escape\\x07HIJACKED text")
time.sleep(0.3)
with open(sys.argv[1] + ".tmp", "w") as f:
    f.write(str(os.getpid()))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(120)
"""


class TitleAdapter(FakeAdapter):
    """ORCH_TTY_FAKE=title: a real child, started as the agent CLIs are, that tries to take over the terminal's title as `claude`
    does. It writes its pid to the file named by ORCH_TTY_GATE when it has tried, then waits to be stopped."""

    def run(self, request):
        run_process([sys.executable, "-c", GRABS_THE_TITLE, os.environ["ORCH_TTY_GATE"]], cwd=request.cwd, cancel=request.cancel, on_line=lambda line: None)
        return AgentResult(agent=self._agent, ok=False, error_kind=ErrorKind.CANCELLED, text="")


WORK_PLAN = {
    "goal": "Add a helper", "assumptions": [], "needs_input": False, "question": None, "test_command": "pytest -q",
    "steps": [{"id": "s1", "title": "Add the helper", "description": "Write the helper.", "files": ["src/helper.py"], "depends_on": [],
               "acceptance": "the tests pass", "risk_flags": []}],
}  # fmt: skip


class WorkingAdapter(FakeAdapter):
    """ORCH_TTY_FAKE=work: a one-step plan, a builder that writes the file, a reviewer that approves. The repo's own test command is
    what runs for real, on this machine (`sandbox: off`)."""

    def run(self, request):
        wanted = (request.json_schema or {}).get("properties", {})
        if "steps" in wanted:
            done = WORK_PLAN
        elif "verdict" in wanted:
            done = {"verdict": "approve", "issues": [], "summary": "fine"}
        else:
            (request.cwd / "src").mkdir(exist_ok=True)
            (request.cwd / "src" / "helper.py").write_text("x = 1\n", encoding="utf-8")
            done = {"summary": "did it", "files_changed": ["src/helper.py"], "tests_added": [], "blocked": False, "question": None, "notes": ""}
        return AgentResult(agent=self._agent, ok=True, error_kind=ErrorKind.OK, structured=done, session_id="w", total_tokens=70)


def make_adapter(name):
    name = getattr(name, "value", name)  # the one-shot commands pass an enum, the shell a string
    if os.environ.get("ORCH_TTY_FAKE") == "block":
        return BlockingAdapter(agent_name=name)
    if os.environ.get("ORCH_TTY_FAKE") == "ask":  # a planner that needs an answer: the run pauses for you
        return FakeAdapter([AgentResult(agent=name, ok=True, error_kind=ErrorKind.OK, structured=ASKING_PLAN, session_id="p", total_tokens=70)] * 3, agent_name=name)
    if os.environ.get("ORCH_TTY_FAKE") == "stream":
        return StreamingAdapter(agent_name=name)
    if os.environ.get("ORCH_TTY_FAKE") == "title":
        return TitleAdapter(agent_name=name)
    if os.environ.get("ORCH_TTY_FAKE") == "work":
        return WorkingAdapter(agent_name=name)
    if os.environ.get("ORCH_TTY_FAKE") == "demo":
        return demo.make_adapter(name)
    if os.environ.get("ORCH_TTY_FAKE") == "stubborn":
        return StubbornAdapter(agent_name=name)
    return FakeAdapter(text=os.environ.get("ORCH_TTY_REPLY", "PONG"), agent_name=name)


if os.environ.get("ORCH_TTY_FAKE") == "demo":
    import demo
    from orch.shell import loop as shell_loop

    demo.guard(Path(os.environ["ORCH_DEMO_ROOT"]))
    welcome = shell_loop._show_welcome

    def welcome_to_the_demo(shell, console):
        welcome(shell, console)
        console.line("Demo: the agents are scripted and the repo is a practice one. Up, then Enter, starts a run.", "warning")

    shell_loop._show_welcome = welcome_to_the_demo
if os.environ.get("ORCH_TTY_BREAK_LOOP"):  # the loop fails (`raise`) or stands still (`stick`) on `/version`
    from orch.shell import dispatch

    def broken(*args):
        if os.environ["ORCH_TTY_BREAK_LOOP"] == "raise":
            raise RuntimeError("the loop failed")
        from orch.shell.controller import RunController

        RunController.pump = lambda self: time.sleep(120)
        return True

    dispatch.COMMAND_HANDLERS["version"] = broken

cli.get_adapter = make_adapter
shell_state.default_get_adapter = make_adapter  # the shell's own factory
versions.cli_version = lambda name: "0.0-test"
sandbox.docker_probe = lambda image: sandbox.ProbeResult(True, True, "sha256:fake", "0.0-test")
_sim = DockerSim()
sandbox.docker_run = _sim.docker_run
sandbox.docker_call = _sim.docker_call

if os.environ.get("ORCH_TTY_PRELUDE"):  # lines on the screen before orch starts, to see whether it clears them
    for i in range(1, 6):
        print(f"old line {i}", flush=True)

cli.app()
