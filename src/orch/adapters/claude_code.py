"""Claude Code adapter: `claude -p --output-format stream-json --verbose` with the prompt on stdin."""

from __future__ import annotations

import json
from dataclasses import dataclass

from .base import AgentAdapter, AgentRequest, AgentResult, ErrorKind
from .common import agent_error, marked_as_error, parse_process_json
from .process import ProcessOutput, child_env, run_process
from .stream import StreamListener

# Removed so claude always uses the Pro login instead of billing an API key.
SCRUBBED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")

# On every worker call (docs/probe-results.md): ignore user/project/local settings and hooks, skip all MCP
# servers, and confine the file tools to the working directories (--add-dir included).
CONFINE_ARGS = ["--restricted", "--strict-mcp-config"]


@dataclass
class CommandSpec:
    argv: list[str]
    env: dict[str, str]
    stdin_text: str | None


def _structured(data: dict) -> dict | None:
    s = data.get("structured_output")
    return s if isinstance(s, dict) else None


class ClaudeCodeAdapter(AgentAdapter):
    name = "claude"

    def build_command(self, request: AgentRequest) -> CommandSpec:
        argv = ["claude", "-p", "--output-format", "stream-json", "--verbose"]  # stream-json needs --verbose
        if request.model:
            argv += ["--model", request.model]
        if request.json_schema is not None:
            argv += ["--json-schema", json.dumps(request.json_schema)]
        if request.resume_id:  # untested against the real CLI
            argv += ["--resume", request.resume_id]
        argv += request.extra_args
        env = child_env(SCRUBBED_ENV, request.env_passthrough)
        for name, value in request.env_overrides.items():
            if name.upper().startswith("ANTHROPIC_"):
                raise ValueError(f"refusing to set {name} on claude: it must always use the Pro login")
            for k in [k for k in env if k.upper() == name.upper()]:
                del env[k]  # Windows env names are not case sensitive: never leave both `Path` and `PATH`
            env[name] = value
        return CommandSpec(argv=argv, env=env, stdin_text=request.prompt)

    def parse_output(self, out: ProcessOutput, request: AgentRequest) -> AgentResult:
        data, failed = parse_process_json("claude", out, request.timeout_s, request.raw_stream_path)
        if failed:
            return failed
        assert data is not None
        text = str(data.get("result") or "").strip()
        if marked_as_error("claude", data):
            msg = text or f"is_error={data.get('is_error')} subtype={data.get('subtype')}"
            return agent_error("claude", msg, data, out, session_id=data.get("session_id"))
        usage = data.get("usage") or {}
        inp = int(usage.get("input_tokens") or 0)
        outp = int(usage.get("output_tokens") or 0)
        c_read = int(usage.get("cache_read_input_tokens") or 0)
        c_write = int(usage.get("cache_creation_input_tokens") or 0)
        models = data.get("modelUsage") or {}
        cost = data.get("total_cost_usd")
        return AgentResult(
            agent="claude",
            ok=True,
            error_kind=ErrorKind.OK,
            text=text,
            structured=_structured(data),
            session_id=data.get("session_id"),
            model=next(iter(models), None) or "",
            duration_ms=int(data.get("duration_ms") or out.elapsed_ms),
            input_tokens=inp,
            output_tokens=outp,
            cache_read_tokens=c_read,
            cache_write_tokens=c_write,
            total_tokens=inp + outp + c_read + c_write,  # claude has no total field
            cost_usd=float(cost) if cost is not None else None,
            raw=data,
            stderr_tail=out.stderr_tail,
        )

    def run(self, request: AgentRequest) -> AgentResult:
        spec = self.build_command(request)
        listener = StreamListener("claude", request)
        out = run_process(
            spec.argv, cwd=request.cwd, env=spec.env, stdin_text=spec.stdin_text, timeout_s=request.timeout_s,
            cancel=request.cancel, on_line=listener.line, raw_stdout_path=request.raw_stream_path,
        )  # on_line is always given: a streaming call is what runs the agent inside a job
        if out.raw_error:
            listener.notice(out.raw_error)
        result = self.parse_output(out, request)
        if result.model == "":
            result.model = request.model
        return result
