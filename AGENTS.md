# AGENTS.md — Firmamentum v2 (`orch`)

Personal Python 3.12 CLI that orchestrates two official coding CLIs as worker agents in isolated git worktrees:
- **Claude Code**, run as `claude -p` (Claude Pro login)
- **Antigravity CLI**, run as `agy -p=` (Google AI Pro login)

`orch run "<task>"` plans the work, builds each step in a worktree outside the repo, runs the repo's configured test command itself, reviews the diff, repairs failures (up to 3 rounds), and commits each step. Only `orch merge` (run by the user) moves the target branch. `orch` never pushes.

## The Five Demons

| Role | Demon | Default models (fallback order) | Tools / mode | Purpose |
| --- | --- | --- | --- | --- |
| Planner | **Laplace** | `claude:opus`, `claude:sonnet` | Read, Grep, Glob | Produces structured JSON plan (`plan.json`) and risk flags |
| Scout | **Brillouin** | `agy:default` | Read-only (`agy --mode plan`) | Optional (`--scout`) repo summary before planning |
| Builder | **Maxwell** | `claude:sonnet` | Read, Grep, Glob, Edit, Write, Bash (test cmd only) | Builds one step at a time in the linked worktree |
| Reviewer | **Loschmidt** | `claude:opus`, `claude:sonnet`, `agy:default` (opt-in) | Read, Grep, Glob (`agy --mode plan`) | Reviews the finished diff against step acceptance |
| Repair | **Descartes** | `claude:sonnet` (resumes Maxwell's session) | Same as Maxwell + quick `retest_command` | Diagnoses test/review failures and applies minimal fixes |

## Setup and Commands

- **Toolchain**: Python 3.12, `uv`, `pytest` (`pytest-xdist`, `pywinpty`, `pyte`).
- **One-time clone setup** (required because `core.hooksPath` lives in `.git/config` and a fresh clone has no gate):
  ```bash
  git config core.hooksPath .githooks
  ```
- **Quick loop** (~12 s; skips git-repo, executor, and ConPTY tests):
  ```bash
  uv run pytest -q -m "not slow"
  ```
- **Full suite** (runs in `.githooks/pre-commit` before every commit; 4 to 8 minutes, depending on power mode and what else runs; stopped after 720 s):
  ```bash
  uv run pytest -q -n 4
  ```
- **Real-terminal (ConPTY) tests** (included in the full suite, skipped by `-m "not slow"`):
  ```bash
  uv run pytest -q -m tty
  ```
- **Serial full suite** (same tests, slower): `uv run pytest -q`

## Standing Rules

1. **No OAuth/credential access**: Never read, copy, or use any OAuth token or credential file.
2. **Official CLIs only**: Only spawn the official `claude` and `agy` executables.
3. **Scrub `ANTHROPIC_*`**: Remove all `ANTHROPIC_*` variables (including `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`) from child environments before spawning `claude`, so it always uses the Claude Pro login.
4. **Probes stay clean**: Probes and `orch doctor` must never touch `~/.claude` or real credentials.
5. **No real CLI calls in tests**: Unit, integration, and tty tests never call real CLIs. Real CLI calls happen only with explicit user OK, using tiny prompts (e.g. `"Reply PONG"`) and the cheapest models (`--model sonnet` for `claude`, default for `agy`).
6. **Ask before adding dependencies**: Ask the user before adding any new dependency beyond what is already in `pyproject.toml`.
7. **Never push to `main`**: Never push to `main` (and ask before pushing any branch). Never touch `main` or tag `v1-qwen-runpod`.
8. **Never use `git commit --no-verify`**: This rule applies to agents and people. Every commit must pass `.githooks/pre-commit` with a clean working tree (all changes staged or stashed). By design, `orch`'s own executor commits in run worktrees skip repo hooks via `-c core.hooksPath=<empty>` (proven by tests) so untrusted repo hooks cannot execute during a run.

## Commit Convention

All commits must use:

```text
<type>(<scope>): <summary>
```

- **type**: `feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `chore`, `build`
- **scope**: one of `shell`, `adapters`, `executor`, `router`, `planner`, `review`, `merge`, `sandbox`, `theme`, `cli`, `config`, `events`, `services`, `runs`, `tests`, `docs`, `tooling` (add a new scope only if none fits)
- **summary**: imperative mood, lower case, no trailing full stop, **max 72 characters for the whole title**
- **body**: explain why, wrapped at 72 characters; keep any existing trailers (e.g. `Co-Authored-By:`) unchanged
- Small, focused commits.

## Additional Rules

Extra reference details live in flat files under `.agents/rules/`:
- `.agents/rules/testing.md` — pytest markers, shell pipe/ConPTY helpers, goldens, and hook/merge gate details.
- `.agents/rules/safety-and-adapters.md` — CLI adapter quirks, env allow-listing, worktree/sandbox guards, and redaction rules.
