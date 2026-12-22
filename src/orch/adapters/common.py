"""Steps shared by the real adapters: turn a ProcessOutput into parsed JSON or a failure."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from .base import AgentResult, ErrorKind, failure, looks_rate_limited
from .process import ProcessOutput
from .stream import final_result

NO_DETAIL = "no error detail on stderr or in the final event"


def structured_rate_limited(agent: Literal["claude", "agy"], data: dict | None) -> bool:
    """Rate limit signalled by the CLI's own structured fields. Never looks at model text or tool output.
    claude: `api_error_status` 429, or `subtype` / `terminal_reason`. agy: `status`."""
    if not isinstance(data, dict):
        return False
    def field_limited(*values: object) -> bool:
        raw = [str(v) for v in values if v]
        return looks_rate_limited(*raw, *(s.replace("_", " ").replace("-", " ") for s in raw))  # `error_rate_limit`

    if agent == "claude":
        if str(data.get("api_error_status")) == "429":
            return True
        return field_limited(data.get("subtype"), data.get("terminal_reason"))
    return field_limited(data.get("status"))


def marked_as_error(agent: Literal["claude", "agy"], data: dict) -> bool:
    """Whether the CLI's own final result says the call failed."""
    if agent == "claude":
        return bool(data.get("is_error")) or data.get("subtype", "success") != "success"
    return data.get("status") != "SUCCESS"


def error_fields(agent: Literal["claude", "agy"], data: dict | None) -> str:
    """The structured fields of a failed result, for an error text. Never the model's words."""
    keys = ("is_error", "subtype", "api_error_status", "terminal_reason") if agent == "claude" else ("status",)
    return ", ".join(f"{k}={data[k]}" for k in keys if data.get(k)) if data else ""


def parse_process_json(
    agent: Literal["claude", "agy"], out: ProcessOutput, timeout_s: int, raw_path: Path | None = None
) -> tuple[dict | None, AgentResult | None]:
    """Return (final_result, None) on success or (None, failed_result). `raw_path` is where the raw output was to be saved."""
    tail = out.stderr_tail
    if out.cancelled:
        return None, failure(agent, ErrorKind.CANCELLED, "cancelled", tail, duration_ms=out.elapsed_ms)
    if out.not_found:
        return None, failure(agent, ErrorKind.NOT_FOUND, out.error, tail)
    if out.error:
        return None, failure(agent, ErrorKind.EXIT_NONZERO, out.error, tail)
    if out.timed_out:
        message = f"timed out after {timeout_s}s"
        if final_result(agent, out.stdout)[0] is not None:  # the CLI finished its work and then did not exit
            message += "; a complete result had arrived"
            if raw_path is not None and not out.raw_error:
                message += f", raw stream: {raw_path}"
        return None, failure(agent, ErrorKind.TIMEOUT, message, tail, duration_ms=out.elapsed_ms)
    stderr = out.stderr.strip()[:500]
    if out.returncode != 0:
        # stderr is the CLI's own log. stdout carries model text and tool output, so it counts only through the structured
        # fields of the final result, and only when that result is itself marked as an error.
        data = final_result(agent, out.stdout)[0]
        if data is not None and marked_as_error(agent, data) and structured_rate_limited(agent, data):
            own = data.get("result" if agent == "claude" else "response")  # the CLI's message: it says when the limit resets
            kind, detail = ErrorKind.RATE_LIMITED, str(own or error_fields(agent, data))[:500]
        elif looks_rate_limited(out.stderr):
            kind, detail = ErrorKind.RATE_LIMITED, stderr
        else:
            kind, detail = ErrorKind.EXIT_NONZERO, stderr or error_fields(agent, data) or NO_DETAIL
        return None, failure(agent, kind, f"exit code {out.returncode}: {detail}", tail, duration_ms=out.elapsed_ms)
    if not out.stdout.strip():
        return None, failure(agent, ErrorKind.EMPTY_OUTPUT, "empty stdout", tail, duration_ms=out.elapsed_ms)
    data, streamed = final_result(agent, out.stdout)
    if data is not None:
        return data, None
    if streamed:
        problem = "the stream ended without a result event"
    else:
        try:
            json.loads(out.stdout)
            problem = "JSON output is not an object"
        except json.JSONDecodeError as e:
            problem = f"invalid JSON ({e})"
    return None, failure(
        agent, ErrorKind.BAD_JSON, f"{problem}: {stderr or NO_DETAIL}", tail, duration_ms=out.elapsed_ms
    )


def agent_error(
    agent: Literal["claude", "agy"], message: str, data: dict, out: ProcessOutput, **kw
) -> AgentResult:
    """For a final result marked as an error: AGENT_ERROR, or RATE_LIMITED if its structured fields or stderr say so. The
    cooldown's reset time and model are read from the text returned here, so when only stderr shows the limit the text is
    stderr's and the model's own words are left out."""
    if structured_rate_limited(agent, data):
        kind = ErrorKind.RATE_LIMITED
    elif looks_rate_limited(out.stderr):
        kind, message = ErrorKind.RATE_LIMITED, out.stderr.strip()[:500]
    else:
        kind = ErrorKind.AGENT_ERROR
    return failure(agent, kind, message, out.stderr_tail, raw=data, duration_ms=out.elapsed_ms, **kw)
