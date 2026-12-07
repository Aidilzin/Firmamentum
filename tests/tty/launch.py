"""What the tty tests run inside the ConPTY: the real `orch` command with fake adapters and no Docker.

Run as `python launch.py [orch arguments]`. Never reaches a real CLI or a real container."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/: docker_sim

from orch import cli, sandbox  # noqa: E402
from orch.adapters.fake import FakeAdapter  # noqa: E402
from docker_sim import DockerSim  # noqa: E402

cli.get_adapter = lambda name: FakeAdapter(text=os.environ.get("ORCH_TTY_REPLY", "PONG"), agent_name=name.value)
sandbox.docker_probe = lambda image: sandbox.ProbeResult(True, True, "sha256:fake", "0.0-test")
_sim = DockerSim()
sandbox.docker_run = _sim.docker_run
sandbox.docker_call = _sim.docker_call

if os.environ.get("ORCH_TTY_PRELUDE"):  # lines on the screen before orch starts, to see whether it clears them
    for i in range(1, 6):
        print(f"old line {i}", flush=True)

cli.app()
