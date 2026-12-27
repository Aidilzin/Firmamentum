---
trigger: model_decision
description: Adapter invocation rules (claude -p stdin, agy -p= last arg, UTF-8, env scrubbing), worktree safety, Docker sandbox fail-closed rules, and probe/transcript redaction.
---

# Safety and Adapter Rules

## CLI Adapters (`src/orch/adapters/`)
- **Claude Code (`claude -p`)**: receives prompts via UTF-8 binary `stdin` (no `\r\n`), reads `structured_output`, runs with `--restricted --strict-mcp-config`, and strips all `ANTHROPIC_*` variables plus `VIRTUAL_ENV` from the child environment.
- **Antigravity CLI (`agy`)**: cannot read stdin and swallows the token after `-p`; pass `-p=<prompt>` as the last argument with `--sandbox` / `--mode plan` as appropriate.
- **Process cleanup**: every spawned child is registered in `process.py` and runs in a job of its own (`winjob.py`); cancellation and the shell's third Ctrl-C end the job and with it the entire process tree. What a child leaves running ends with the call.
- **Hidden console**: on Windows each child (an agent CLI, docker, a test command) runs in a hidden console of its own (`CREATE_NO_WINDOW` in `winjob.py`) with stdin closed. `claude` sets the title of the console it is in, which would otherwise be the terminal tab running `orch`. Ctrl-C does not reach these children by itself: orch ends them.
- **Rate limits**: detect rate limits only from stderr and structured error fields, never from model response text.

## Worktrees, Sandbox, and Post-Checks
- Linked worktrees live outside the repo under `%LOCALAPPDATA%\orch\wt\...`. Destructive git operations verify the path is a linked `orch` worktree first.
- `orch`'s own git commits and merges pass `-c core.hooksPath=<empty> -c core.fsmonitor=false` so repo hooks cannot execute during automated runs.
- git runs through `gitproc.py`: a hidden console, closed stdin, a job, and every prompt turned off (`GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, `SSH_ASKPASS_REQUIRE=force`). `git commit` has a 60 s limit because a signing program may hang. Whoever handles Ctrl-C calls `gitproc.hurry()`: a running git gets 2 s, then it is ended; a left `index.lock` is named, never deleted.
- Test commands come only from `config.yaml`, never from a generated plan.
- Docker sandbox is fail-closed unless explicitly set to `sandbox: off` per repo; containers carry `orch.run` and `orch.pid` labels for orphan cleanup.

## Shell Console, Transcripts, and Probes
- Untrusted text (diffs, model output, test logs, errors) passes through `ShellConsole` sanitization (`safe()` / `_Clean`) to neutralize control/escape sequences.
- Agent output (`ShellConsole.demon`) and sensitive bodies (`ShellConsole.private`: plans, diffs, `/answer` and `/ask` text) are never written to transcripts.
- `orch doctor` and probes never read `~/.claude` or real credentials.
