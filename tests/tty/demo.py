"""Try full-screen mode without any agent: `uv run python tests/tty/demo.py`.

The real `orch` in full-screen mode, in a practice repo and a data folder that are made for it in the temp folder and removed at the
end. The agents are scripted: a run plans two steps, builds them with tool lines, stops for your approval, reviews and finishes. No
quota is used. `guard` refuses to start claude, agy or docker and to open any other repo, whatever you type.

Arguments go to orch (`--ascii`, `--theme light`, `--inline` for the same thing inline). ORCH_DEMO_SPEED=4 makes it four times as fast."""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

NEVER = {"claude", "agy", "docker"}
TASK = "/run add a slug helper and use it in the title code"
HELPER = 'def slug(text):\n    return "-".join(text.lower().split())\n'
COMMAND = f'"{Path(sys.executable).as_posix()}" check.py'
PLAN = {
    "goal": "Titles get a slug", "assumptions": ["ASCII titles only"], "needs_input": False, "question": None, "test_command": COMMAND,
    "steps": [
        {"id": "s1", "title": "Add the helper", "description": "Write slug().", "files": ["src/slug.py"], "depends_on": [],
         "acceptance": "slug('A b') is 'a-b'", "risk_flags": []},
        {"id": "s2", "title": "Use it in the title code", "description": "Call slug().", "files": ["src/title.py", ".env.example"], "depends_on": ["s1"],
         "acceptance": "the title code uses slug()", "risk_flags": []},
    ],
}  # fmt: skip
CALLS = {
    "plan": [("Read", "README.md"), ("Glob", "src/**/*.py"), ("Read", "src/title.py"), ("Grep", "def title"), ("Read", "check.py")],
    "s1": [("Read", "src/title.py"), ("Write", "src/slug.py"), ("Bash", "python check.py"), ("Edit", "src/slug.py")],
    "s2": [("Read", "src/slug.py"), ("Read", "src/title.py"), ("Grep", "TITLE"), ("Edit", "src/title.py"), ("Write", ".env.example"), ("Bash", "python check.py")],
    "review": [("Read", "src/slug.py"), ("Grep", "slug("), ("Read", "src/title.py")],
}


def make_adapter(name: str):
    """A scripted agent (launch.py gives it to orch when ORCH_TTY_FAKE=demo)."""
    from orch.adapters.base import AgentResult, AgentStreamEvent, ErrorKind
    from orch.adapters.fake import FakeAdapter

    gap = 0.7 / float(os.environ.get("ORCH_DEMO_SPEED", "1"))

    class DemoAdapter(FakeAdapter):
        def run(self, request):
            wanted = (request.json_schema or {}).get("properties", {})
            if "steps" in wanted:
                calls, done = CALLS["plan"], PLAN
            elif "verdict" in wanted:
                calls, done = CALLS["review"], {"verdict": "approve", "issues": [], "summary": "Does what the step asks."}
            elif wanted:
                step = "s2" if (request.cwd / "src" / "slug.py").exists() else "s1"
                files = {"src/slug.py": HELPER} if step == "s1" else {
                    "src/title.py": "from slug import slug\n\n\ndef title(text):\n    return slug(text)\n", ".env.example": "TITLE_STYLE=slug\n"}  # fmt: skip
                calls = CALLS[step]
                done = {"summary": "Done.", "files_changed": sorted(files), "tests_added": [], "blocked": False, "question": None, "notes": ""}
            else:
                calls, done = [], None
            for tool, target in calls:
                if request.cancel is not None and request.cancel.wait(gap):
                    return AgentResult(agent=self._agent, ok=False, error_kind=ErrorKind.CANCELLED, text="")
                if request.on_event:
                    request.on_event(AgentStreamEvent("tool_use", tool=tool, target=target))
            time.sleep(gap)
            if done and "files_changed" in done:
                for path, text in files.items():
                    (request.cwd / path).write_text(text, encoding="utf-8")
            return AgentResult(agent=self._agent, ok=True, error_kind=ErrorKind.OK, structured=done, session_id="demo", total_tokens=1200,
                               text="This is the demo: no agent was asked.")  # fmt: skip

    return DemoAdapter(agent_name=name)


def guard(root: Path) -> None:
    """Nothing outside the demo can be reached from this process: no agent, no docker, no other repo."""
    from orch import session
    from orch.adapters import winjob
    from orch.config import ConfigError
    from orch.shell import state

    def refuse(program) -> None:
        if Path(str(program)).stem.lower() in NEVER:
            raise FileNotFoundError(f"the demo never starts {Path(str(program)).stem}")

    spawn, popen, resolve = winjob.spawn, subprocess.Popen.__init__, session.resolve_repo

    def guarded_spawn(argv, **kw):
        refuse(argv[0])
        return spawn(argv, **kw)

    def guarded_popen(self, args, *rest, **kw):
        refuse(args if isinstance(args, str) else args[0])
        return popen(self, args, *rest, **kw)

    def guarded_repo(*args, **kw):
        repo = resolve(*args, **kw)
        if not repo.path.resolve().is_relative_to(root):
            raise ConfigError("the demo works only in its own practice repo")
        return repo

    winjob.spawn, subprocess.Popen.__init__ = guarded_spawn, guarded_popen
    session.resolve_repo = state.resolve_repo = guarded_repo


def make_place(root: Path) -> tuple[Path, dict[str, str]]:
    """The practice repo and the environment for orch."""
    import yaml

    repo, local = root / "practice", root / "local"
    (repo / "src").mkdir(parents=True)
    (local / "orch").mkdir(parents=True)
    (repo / "README.md").write_text("# practice\n", encoding="utf-8")
    (repo / "src" / "title.py").write_text("def title(text):\n    return text\n", encoding="utf-8")
    (repo / "check.py").write_text("import time\nprint('checking')\ntime.sleep(1)\nprint('3 passed')\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.name=demo", "-c", "user.email=demo@example.invalid", "commit", "-q", "-m", "start"]):  # fmt: skip
        subprocess.run(["git", *args], cwd=repo, check=True, stdin=subprocess.DEVNULL, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull})
    for key, value in {"user.name": "demo", "user.email": "demo@example.invalid", "commit.gpgsign": "false"}.items():
        subprocess.run(["git", "config", key, value], cwd=repo, check=True, stdin=subprocess.DEVNULL)
    data = yaml.safe_load((HERE.parents[1] / "config.yaml").read_text(encoding="utf-8"))
    data["repos"] = {"practice": {"path": str(repo), "test_command": COMMAND, "sandbox": "off"}}
    (root / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    (local / "orch" / "shell_history").write_bytes(f"\n# demo\n+{TASK}\n".encode())
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "ORCH_")) or k == "ORCH_DEMO_SPEED"}
    env.update(LOCALAPPDATA=str(local), ORCH_CONFIG=str(root / "config.yaml"), ORCH_TTY_FAKE="demo", ORCH_DEMO_ROOT=str(root), PYTHONUTF8="1")
    return repo, env


def _writable(func, path, _) -> None:
    os.chmod(path, stat.S_IWRITE)  # git's object files are read-only
    func(path)


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="orch-demo-")).resolve()
    try:
        repo, env = make_place(root)
        for name in ("SIGINT", "SIGBREAK"):  # they are for orch
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), lambda *_: None)
        mode = [] if "--inline" in sys.argv else ["--fullscreen"]
        return subprocess.call([sys.executable, str(HERE / "launch.py"), *mode, *sys.argv[1:]], cwd=repo, env=env)
    finally:
        shutil.rmtree(root, onexc=_writable) if _is_ours(root) else None


def _is_ours(root: Path) -> bool:
    return root.name.startswith("orch-demo-") and root.parent == Path(tempfile.gettempdir()).resolve()


if __name__ == "__main__":
    sys.exit(main())
