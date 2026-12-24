"""What the tty tests run inside the ConPTY: the real `orch` command with fake adapters and no Docker.

Run as `python launch.py [orch arguments]`. Never reaches a real CLI or a real container."""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/: docker_sim

from orch import cli, sandbox  # noqa: E402
from orch.shell import state as shell_state  # noqa: E402
from orch.adapters.base import AgentResult, AgentStreamEvent, ErrorKind  # noqa: E402
from orch.adapters.fake import FakeAdapter  # noqa: E402
from orch.adapters.process import run_process  # noqa: E402
from docker_sim import DockerSim  # noqa: E402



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
    if os.environ.get("ORCH_TTY_FAKE") == "stubborn":
        return StubbornAdapter(agent_name=name)
    return FakeAdapter(text=os.environ.get("ORCH_TTY_REPLY", "PONG"), agent_name=name)


cli.get_adapter = make_adapter
shell_state.default_get_adapter = make_adapter  # the shell's own factory
sandbox.docker_probe = lambda image: sandbox.ProbeResult(True, True, "sha256:fake", "0.0-test")
_sim = DockerSim()
sandbox.docker_run = _sim.docker_run
sandbox.docker_call = _sim.docker_call

if os.environ.get("ORCH_TTY_PRELUDE"):  # lines on the screen before orch starts, to see whether it clears them
    for i in range(1, 6):
        print(f"old line {i}", flush=True)

cli.app()
