<div align="center">

# Firmamentum

**A multi-agent orchestrator that runs Claude Code and Antigravity CLI on your own subscriptions.**

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white)
![Tests: 260 passing](https://img.shields.io/badge/tests-260%20passing-brightgreen)

</div>

## Why

Your Claude Pro and Google AI Pro plans already include two strong coding agents, but each one works alone and by hand. Firmamentum (the `orch` command) drives the two official CLIs for you: it plans a task, builds it step by step in a git worktree, runs your tests itself, has a second model review the diff, and stops for you before anything sensitive. It never reads a login token and it never pushes.

<!--
Demo GIF placeholder (the file is not in the repo yet).
To record it:
  1. Open Windows Terminal and run:  uv run python scripts/make_practice_repo.py
  2. Start a recorder such as ScreenToGif (Windows) at about 100 columns wide.
  3. Run:  uv run orch run "Make slugify in src/practice/text.py strip accents" --repo practice
  4. Stop at the "Result: done" line and keep the GIF under 10 MB.
  5. Save it as docs/assets/demo.gif, then remove this comment.
-->
![Demo of orch run on the practice repo](docs/assets/demo.gif)

## Contents

- [Meet the demons](#meet-the-demons)
- [How it works](#how-it-works)
- [Quickstart](#quickstart)
- [Setup on Windows](#setup-on-windows)
- [Commands](#commands)
- [The shell](#the-shell)
- [Screens, theme and doctor](#screens-theme-and-doctor)
- [Configuration](#configuration)
- [Safety model](#safety-model)
- [Cost](#cost)
- [Roadmap](#roadmap)

## Meet the demons

Five roles do the work. Each one is named after a thought experiment, and each reads its agent and model from `config.yaml`.

| Demon | Role | Default models | Tools | Why the name fits |
|---|---|---|---|---|
| **Laplace** | Planner | `claude:opus`, then `claude:sonnet` | Read, Grep, Glob only | Laplace's demon predicts the whole future from the present. This one predicts the steps before any code is written. |
| **Brillouin** | Scout (optional, `--scout`) | `agy:default` | Read only (`agy --mode plan`) | Brillouin's demon must observe before it can act. This one reads the repo first and summarizes it for Laplace. |
| **Maxwell** | Builder | `claude:sonnet` | Read, Grep, Glob, Edit, Write, and Bash limited to the test commands | Maxwell's demon sorts molecules one at a time. This one sorts out exactly one step of the plan and builds it. |
| **Loschmidt** | Reviewer | `claude:opus`, `claude:sonnet`, `agy:default` | Read, Grep, Glob only (agy: `--mode plan`) | Loschmidt ran the physics backwards to test it. This one reads the finished diff backwards against the step and its acceptance. |
| **Descartes** | Repair | `claude:sonnet` | Same as Maxwell, plus the quick `retest_command` | Descartes doubts everything until the evidence agrees. This one distrusts the failing test, finds the real cause, and makes the smallest fix. |

Maxwell and Descartes are Claude only, because `agy` has no tool allow-list. The role instructions live in `src/orch/roles/` (the scout prompt is built into `planner.py`).

## How it works

```mermaid
flowchart TD
    A([orch run request]) --> B[Laplace plans<br/>plan.json with steps and risk flags]
    B -- risk flag --> S1{{STOP: awaiting approval}}
    S1 -- you approve --> C
    B -- no flag --> C[Create git worktree<br/>branch orch/run-id]
    C --> D[Maxwell builds one step]
    D --> E[Post-checks:<br/>protected paths, dependency files, removed tests]
    E -- flagged --> S2{{STOP: awaiting approval}}
    S2 -- you approve per file --> F
    E -- clean --> F[orch runs your test_command]
    F -- fail --> R[Descartes repairs<br/>max 3 rounds]
    F -- pass --> G[Loschmidt reviews the diff]
    G -- reject --> R
    R --> E
    R -- rounds used up --> S3{{STOP: approve --retry or reject}}
    D -- blocked --> S4{{STOP: needs your answer}}
    G -- approve --> H[Commit orch sN: title]
    H --> I{More steps?}
    I -- yes --> D
    I -- no --> J([Run done])
    J --> K[You run orch diff, then orch merge]
```

Steps marked STOP pause the run and print the exact next command. Everything else runs on its own. If an agent hits a usage limit, the router moves to the next entry for that role once. If nothing is left, the run pauses and `orch resume` continues it later.

## Quickstart

```powershell
git clone -b v2 https://github.com/Aidilzin/Firmamentum.git; cd Firmamentum
uv sync
uv run orch version
uv run python scripts/make_practice_repo.py
uv run orch run "Make slugify in src/practice/text.py strip accents" --repo practice
```

Run them one at a time. Read the next section first if `claude` or `agy` is not logged in yet. The last command uses real quota, roughly 250k tokens (see [Cost](#cost)). When it finishes, review the result with `uv run orch diff <run-id> --repo practice`.

## Setup on Windows

Requirements: Windows 11 (tested), Python 3.12, [uv](https://docs.astral.sh/uv/), git, the Claude Code CLI logged in with a **Claude Pro** account, and the Antigravity CLI (`agy`) logged in with a **Google AI Pro** account.

1. Install both CLIs and check that a fresh terminal finds them: `claude --version`, then `orch version` (it also prints the `agy` version).
2. Log in once by hand. Run `claude` and choose the subscription login. Run `agy` and sign in with the Google account that has AI Pro.
3. In this repo run `uv sync`, then `uv run pytest -q`. The tests use a fake adapter and never call a real CLI.

<details>
<summary><strong>Windows pitfalls (read this if a call bills the wrong account or does nothing)</strong></summary>

- **Log in with the Pro plan, not the Console.** When `claude` asks how to log in, choose the Claude account with a subscription (Pro or Max). The Anthropic Console option bills API credits.
- **Check `~/.claude/settings.json`** (`%USERPROFILE%\.claude\settings.json`). If it has an `env` block with `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY`, or Ollama or proxy settings, `claude -p` talks to that endpoint instead of your Pro plan. Remove those entries or keep them out of the profile you use here. `orch` strips `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_BASE_URL` from the child process environment, but it cannot undo what the settings file sets.
- **Unset `ANTHROPIC_API_KEY`.** Check that `$env:ANTHROPIC_API_KEY` is empty in PowerShell and remove it from your user environment variables if it is set. With it set, Claude Code bills the API key instead of the Pro plan.
- **Fix PATH.** If `claude` or `agy` is not found in a new terminal, add their install folders to your user `PATH` and reopen the terminal.
- **Run one PowerShell command at a time.** Paste commands separately, not as a block, so you can see which one fails.
- **Do not set `VIRTUAL_ENV` by hand.** `orch` removes it from every child process (uv prints a noisy warning otherwise).

</details>

## Commands

Every command that takes a run id also accepts a unique prefix of it and `--repo <name-or-path>` (default: the current directory). Examples use a short prefix.

| Command | What it does | Example |
|---|---|---|
| `ask` | Sends one prompt to one CLI and logs the usage | `orch ask --agent claude --model sonnet --prompt "Reply PONG"` |
| `usage` | Calls, tokens and failures per agent and model (`--days`, `--window 5h`, `--json`) | `orch usage --window 24h` |
| `cooldowns` | Lists active rate-limit cooldowns, or clears them with `--clear [claude\|agy]` | `orch cooldowns --clear claude` |
| `doctor` | Checks the setup: tools, logins, leftover env vars, config, repos, paths (`--live` makes one tiny call per CLI) | `orch doctor` |
| `version` | Prints the orch, claude and agy versions (costs no quota) | `orch version` |
| `sandbox build` | Builds the Docker sandbox image from `sandbox/` (needs Docker running and network) | `orch sandbox build` |
| `sandbox check` | Shows whether a repo's tests would use the sandbox and the exact `docker run` command. Runs nothing | `orch sandbox check --repo orch` |
| `sandbox test` | Runs a repo's tests in the sandbox by hand, through the same code a real run uses. No model call (`--src DIR`, `--retest`, `--timeout S`, `--probe` plants four escape attempts) | `orch sandbox test --repo practice --probe` |
| `plan` | Asks Laplace for a plan and stores it (`--scout` adds Brillouin) | `orch plan "add a --json flag to usage" --repo orch` |
| `runs` | Lists stored runs, newest first | `orch runs --repo orch` |
| `show` | Prints a stored plan | `orch show 20261110T --repo orch` |
| `exec` | Executes a stored plan in a new worktree, no merge | `orch exec 20261110T --repo orch` |
| `run` | Plans, then executes, in one go | `orch run "add password reset" --repo orch` |
| `resume` | Continues after a pause or crash (`--force` ignores `resume_after`) | `orch resume 20261110T --repo orch` |
| `status` | Steps, tests, rounds, verdicts, tokens by role, and what you need to do | `orch status 20261110T --repo orch` |
| `approve` | Approves a stopped step and continues (`--step`, and `--retry` after repairs ran out) | `orch approve 20261110T --step s1 --repo orch` |
| `reject` | Rejects a step and stops the run | `orch reject 20261110T --step s1 --repo orch` |
| `answer` | Answers a planner or builder question | `orch answer 20261110T "use sqlite" --step s1 --repo orch` |
| `diff` | Shows a run's diff (`--step sN`). Stopped steps show their uncommitted changes | `orch diff 20261110T --step s1 --repo orch` |
| `merge` | Builds the `--no-ff` merge result without touching your checkout, runs the tests on it (in the container for a docker repo), and moves your current branch only if they pass (`--allow-main`). On a failure nothing changes | `orch merge 20261110T --repo orch` |
| `clean` | Removes the worktree and keeps the branch | `orch clean 20261110T --repo orch` |

Exit codes of `plan`, `exec`, `run`, `resume`, `approve` and `answer`: 0 done, 1 failed, 2 needs input, needs approval or refused, 3 paused, 130 stopped by you.

**Ctrl-C.** One press stops the current agent call and saves the run; a second press stops at once. During a build, `orch resume` continues the step. During planning (`plan`, the first part of `run`, or `answer` for a planner question) there is no plan to resume, so orch prints the `orch plan "..."` command that starts again; after `answer` the question simply stays open.

**Live view.** `exec`, `run`, `resume`, `approve` and `answer` draw the constellation and one line per demon (see [Screens, theme and doctor](#screens-theme-and-doctor)), with the model used (marked `(fallback)` when it is not the first choice), plus a footer with total tokens and run status. When a run stops, a panel says what happened, why, and the exact next command. Use `--plain`, or pipe the output, for line-by-line text with a `--- STOPPED ---` block instead.

**Practice mode.** `orch run` and `orch exec` accept `--hidden-tests DIR`. It copies the files of `DIR` into the worktree's `tests/` after Maxwell finishes the first step and before the checks, so Maxwell never saw them and a real repair round happens. Use it for practice repos only. `DIR` must be outside the repo and outside any worktree, and its file names must not already exist in `tests/`. Create the practice repo with `uv run python scripts/make_practice_repo.py`. It makes `C:\projects\orch-practice` and the uncommitted sibling `C:\projects\orch-practice-hidden`. The request used for the practice checks is narrow on purpose, so the builder does not cover the hidden tests (repeated separators, trimming `-`) on the first try:

```powershell
uv run orch run "Make slugify in src/practice/text.py strip accents, for example 'Café' becomes 'cafe'" --repo practice --hidden-tests ../orch-practice-hidden
```

The reviewer and the repair agent are told the copied files were added on purpose. Repair must not delete or edit them.

## The shell

Typing `orch` in a terminal opens a shell that stays open, like `claude` or `agy`. It is inline: no full-screen app, and everything stays in your scrollback. `orch shell` opens it explicitly. When stdin or stdout is not a terminal, or `ORCH_NO_SHELL=1` is set, `orch` prints the home screen and exits as before; the one-shot commands are unchanged.

**What you see.** The shell first clears the visible screen (not the scrollback; turn it off with `ui: { clear_on_start: false }`), so the card starts at the top. On exit it prints one dim line instead, `orch closed · 3 commands · last run <id> <status>`. A framed welcome card is printed once (wordmark, repo, sandbox, tokens in the last 5h, the five demons, `/help for commands`). At the bottom is a bordered input box (`› `) with a one-line status row under it: a hint while idle, then repo, current run and its status, 5h tokens and cooldowns on the right (`sandbox OFF` in the warning colour for a repo that has it). Narrow terminals drop cooldowns, then 5h, then the hint, then the run; the repo always stays. When you press Enter the box disappears and your line is echoed as `› text`, with the output below it. While a job works the left of the status row shows the working demon with a spinner (see Running work).

**Slash menu.** Typing `/` opens a menu under the box with each command and a one-line description (no descriptions under 60 columns). Commands that only read come first, then the ones that spend quota or remove something, so `/st` highlights `/status`, not `/stop`. Up and down move the highlight (the text you typed is not changed), Esc closes it, and the next character reopens it.

| Key | Menu open | No menu |
| --- | --- | --- |
| Enter | The highlighted command name: if the command needs no argument (`/status`, `/runs`, `/usage`, `/help`, `/exit`) it runs at once; if it needs one (`/run`, `/plan`, `/answer`, `/use`, `/ask`, `/sandbox`) it is filled in with a trailing space and waits. The full name already typed runs as typed (`/run` is not turned into `/runs`). In an argument menu (run ids, repos, steps, flags) the highlighted item is filled in and waits; with nothing highlighted the line runs as typed. | Runs the line. |
| Tab | Fills in the highlighted item (the first when nothing is), with a trailing space for a command name. Never runs anything. | Opens the menu. |
| Esc | Closes the menu, keeps the text. | |

**Look fallbacks.** `--ascii` (or `/ascii on`, or a console that cannot show the glyphs) draws `+-|` borders, `>` and ASCII glyphs. `NO_COLOR` keeps the shapes with no colour; the chosen menu row is marked with `›` and bold, and no background or reverse video is ever used. The classic Windows console (the PowerShell 5.1 window; neither `WT_SESSION` nor `TERM_PROGRAM` is set) gets square corners `┌┐└┘` because its font has no rounded ones; Windows Terminal and VS Code get rounded.

**Continuing a session.** `orch -c` (or `orch --continue`, or `orch shell -c`) opens the shell and shows the last 50 lines of the previous session again, in dim, under a line that says which session they came from. It also puts the current run back, if that run still exists. Sessions are per repo, like `claude --continue`: inside a configured repo it continues that repo's newest session; in a folder that is in no configured repo it continues the newest session of any repo, moves to that repo and says which one it picked. If there is nothing to continue, it says so and starts a new session. `-c` cannot be combined with a subcommand, and without a terminal it prints the home screen with a note.

**What is saved.** While the shell runs it writes `%LOCALAPPDATA%\orch\transcripts\<start>-<n>-<pid>.jsonl` (next to `shell_history`, never inside a repo; user-only permissions on Linux and macOS). The first line holds the repo, so finding a repo's newest session needs no index. Each later line is one typed line, one piece of printed text, or the current run id, as plain text. A `/repo` switch starts a new file for that repo, an empty session leaves no file, and only the newest 5 per repo and 30 days are kept. Turn it off with `ui: { keep_transcript: false }`; `/forget` deletes every saved transcript after asking.

**What is never saved.** Credentials and tokens: the value of any environment variable that looks like one (`ANTHROPIC_*`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `*_KEY`, `AUTH`, ...) and anything shaped like a key, token, JWT or private key, or written as `password=...`, becomes `[redacted]`. What a demon or an agent says (model prompts and raw agent output) is shown but not saved. The bodies of `/diff` and `/show` are replaced by `(diff not stored)` and `(plan not stored)`. The text of `/answer` and `/ask` is not saved, and neither is a `[y/N]` answer other than yes or no. Escape sequences and control characters are removed and every line is cut at 500 characters. The task text of `/run` and `/plan` is saved, as `shell_history` already keeps it.

**Which repo.** If the current folder is inside a repo from `config.yaml`, that repo is used. Otherwise the repo you last chose with `/repo` is used (remembered in `%LOCALAPPDATA%\orch\shell.json`, together with the theme from `/theme`), else the folder itself. Model overrides from `/model` are never saved.

**Typing.** Enter runs the line; Ctrl+J adds a line (a pasted block keeps its lines, a line ending in `\` also continues). Tab completes commands, flags that are not used yet, run ids (newest first, with their status), `@last`, repo names, the steps of the current run that wait for you, `role=model`, directories and the closed word sets. Grey text from your history is accepted with the right arrow. Ctrl+R searches the history (Enter accepts, Ctrl+G cancels). Ctrl+G opens the line in `$VISUAL`, else `$EDITOR`, else Notepad; the editor has to wait until you close it (Windows 11 Notepad does not: set `$env:EDITOR = "code --wait"` and the shell says so when the editor returned at once). `?` on an empty line prints the key list. Ctrl-C clears the line, Ctrl-D leaves. History is `%LOCALAPPDATA%\orch\shell_history` (5,000 lines, never inside a repo).

**Running work.** `/run`, `/plan`, `/exec`, `/resume`, `/approve`, `/answer`, `/reject`, `/merge`, `/ask` and `/sandbox test` run inside the shell, one job at a time, on a background worker; the box stays usable and the output is printed above it. Each asks first (`[y/N]`, default No; `/run` and `/plan` also show who plans and builds and the token range) and refuses before asking when it cannot work (no test command, no Docker). Typing a task without a slash asks `Run this task? [r]un  [p]lan  [N]o`; Enter, Ctrl-C and anything else is No, so nothing runs unasked. While a job works the left of the status row shows the working demon, its phase, step n of m and the elapsed time (`Maxwell building s2 · 2/3 · 1:23 · Esc stop`; narrower windows drop words, under 60 columns only `◆ 2/3 1:23`), and the tab title follows (`◆ 2/3 · orch · repo`).

- **Stopping.** Esc on an empty line, or `/stop`, stops the run: the step in progress is written back and `/resume` continues it, finished steps are kept. Esc with text in the box, or inside a history search, never stops anything. Ctrl-C on an empty line: once stops, twice stops now, three times kills every child process tree it started and leaves with exit code 130 (with text in the box it only clears the line). `/exit` and Ctrl-D during a run ask `A run is working. Stop it and leave? [y/N]`. The status row says what the next Ctrl-C does.
- **Typing during a run.** `/status /stop /usage /cooldowns /help /theme` and `?` answer at once (`/status` shows the run from its last event, never from a file being written). `/exec /resume /approve /answer /reject /merge /clean /use /repo` are refused, because they act on a run's state: use them after it stops. Everything else, free text included, is queued (`· queued 2: /diff`, `2 queued` in the status row) and runs in order when the job ends, each with its own question; the draining stops at the first one that starts a job. If you stopped the run, nothing queued runs (`2 queued lines not run`); Up on an empty line brings the newest queued line back into the box.
- **When the run needs you.** A run that ends awaiting approval, or with a question for you, rings the terminal bell once, shows `! needs you: approve s2 · /approve` in the status row (`! approve s2` when compact, `! s2` when minimal) and `! needs you` in the tab title, until the run's state changes. `/approve` and `/answer` continue it in place. Runs that end done, failed or cancelled do not ring.

**Full-screen mode (new, off by default).** `orch --fullscreen` (or `orch shell --fullscreen`, also with `-c`) gives the shell a screen of its own: the output scrolls above an input box that stays at the bottom, and your old terminal is back as it was when you leave. `ui: { screen: full }` makes it the default and `--inline` wins over that. Wheel, PgUp/PgDn and Ctrl+Up/Down scroll, Ctrl+Home/End go to the oldest and the newest line. orch takes the mouse, so hold Shift to select text (`ui: { mouse: false }` leaves the mouse to the terminal). A dumb terminal, a window under 30x10 and the classic PowerShell window open inline, with one line that says why.

**Looks and motion.** `/theme dark|light|mono|high-contrast`: `mono` has no hue, `high-contrast` uses saturated colours; both have a dark and a light variant picked from the terminal's background and keep every word colour at 4.5:1 or better against black or white (tested). `ui: { reduced_motion: true }` replaces the spinner with a steady marker and redraws once a second. `ui: { tab_title: false }` stops the shell from setting the terminal tab title.

**What works now.** Everything in the command table: `/help [command]`, `/exit`, `/clear`, `/forget`, `/repo`, `/use`, `/model`, `/theme`, `/ascii`, the read-only commands `/status /runs /show /diff /clean /usage /cooldowns /doctor /version /sandbox check`, and the run commands above. They print the same text as their one-shot twins, with the next steps written as slash commands (`/approve s2`, and `/use <run>, then ...` for a run that is not the current one). `[run]` is an id, a unique prefix, `@last`, or the current run. Text from agents, plans and diffs is shown with control characters made visible (`^[`), so it cannot move the cursor or hide output. The run commands spend plan quota exactly like their one-shot twins.

## Screens, theme and doctor

**Home.** `orch` with no arguments prints the wordmark once, then your repos, the model each demon tries first, tokens used in the last 5h and 24h, active cooldowns, the latest run and a few example commands. `orch --help` is the normal help.

**Constellation.** Steps are drawn as stars, with one line for each demon that has run or is running:

```
✦───✦───✧───·  step 3 of 4 · Add tests
✦ Laplace     planned 4 steps            opus · 44k
◆ Maxwell     building s3                sonnet · 0:41
```

`✦` done, `✧` running (in the colour of the demon working), `·` pending, `✗` failed, `!` needs you. Every state also has a glyph and a word, never colour alone. `orch status` shows the same header above its step table, with a `time` column filled from the `started_at` / `ended_at` stamps the executor now writes to `meta.json` (older runs show `-`).

| Demon | Role | Glyph | ASCII | Dark | Light |
|---|---|---|---|---|---|
| Laplace | planner | ✦ | `*` | `#7AA2F7` | `#2E5EAA` |
| Brillouin | scout | ◎ | `o` | `#7DCFFF` | `#0E7C86` |
| Maxwell | builder | ◆ | `#` | `#FF9E64` | `#B85C00` |
| Loschmidt | reviewer | ↺ | `<` | `#BB9AF7` | `#7A4FC2` |
| Descartes | repair | ✚ | `+` | `#F38BA8` | `#B4235A` |

**Theme.** Choose with, in this order: `--theme dark|light` (before the subcommand: `orch --theme light status ...`), the `ORCH_THEME` environment variable, `ui: { theme: light }` in `config.yaml`, or what `/theme` remembered in the shell. When none of those is set, the shell asks the terminal for its background colour once at launch (OSC 11, 0.25 s at most; Windows Terminal, VS Code, iTerm2, kitty and xterm answer) and picks dark or light to match. If the terminal does not answer, or the shell is not running, the default is dark; the one-shot commands never ask. The shell warns once when the light theme is used on a terminal that reported a dark background. No background colour is ever set. `NO_COLOR` turns colour off and keeps the glyphs. `--ascii`, or a terminal that cannot encode the glyphs, switches to `* o # < +` and `[ok] [!] [x]`.

**`orch doctor`.** Prints `✓` / `!` / `✗` per check with a one-line fix, never a secret value, and exits 1 if any check is `✗`. It checks Python, `uv`, `git`, `claude` and `agy` (found, `--version`, on PATH), `ANTHROPIC_API_KEY` / `AUTH_TOKEN` / `BASE_URL` in the process and the Windows user environment, `~/.claude/settings.json` (an `ANTHROPIC_*` `env` block, or a local `model` such as `qwen3:8b`, which points Claude Code away from your Pro login), the Claude login type (via `claude auth status`, which makes no model call; `agy` has no such command, so doctor tells you to check it by hand), `config.yaml`, each repo (path, git, `test_command`), that the worktree root and usage DB are writable, `tzdata`, and active cooldowns. `agy` missing is `!`, and `✗` only when planner, builder, reviewer or repair lists agy entries only (scout is opt-in: it shows `!` "orch run --scout will not work"). Sandbox containers are labelled `orch.run=<run id>` and `orch.pid=<orch process>`; `orch doctor` and every shell launch remove the ones whose orch process is gone or whose run is not executing, one line each (a container from `orch sandbox test` is only reported while its process may be alive), and the third Ctrl-C in the shell removes the containers that shell started. `orch doctor --live` asks for confirmation, then sends one "Reply PONG" to each CLI (cheapest model) to prove the logins work; it costs plan quota, so it is off by default.

## Configuration

Everything is in `config.yaml`. `--model role=model` on any command puts that model first for the role, for example `--model builder=opus`. `ORCH_CONFIG` overrides the config path.

```yaml
roles:                                  # ordered fallback lists of agent:model
  planner:  [claude:opus, claude:sonnet]                # Laplace
  scout:    [agy:default]                               # Brillouin; agy:default = agy with no --model
  builder:  [claude:sonnet]                             # Maxwell; builder and repair: claude only
  reviewer: [claude:opus, claude:sonnet, agy:default]   # Loschmidt
  repair:   [claude:sonnet]                             # Descartes
cooldown_minutes: 60                    # used when a limit message has no parsable reset time
approval_rules:                         # the stops listed under "Safety model"
  - merge_to_main
  - delete_outside_worktree
  - touches_auth_payments_secrets_env
  - db_migration_or_schema
  - new_dependency
  - tests_fail_after_3_repairs
  - tests_removed
  - plan_needs_input
  - all_agents_rate_limited
review: per_step                        # per_step | off
max_repair_rounds: 3
allow_agy_reviewer: false               # agy only reviews when true (its read-only mode is only partly verified)
post_checks:                            # optional: file patterns that stop a step for approval (defaults shown in "Safety model")
  protected_words: [secret, credential, token, password, auth, payment]
ui: { theme: dark, clear_on_start: true, keep_transcript: true }  # keep_transcript: the shell saves its session so `orch -c` can show it again; theme: dark | light (optional; unset = follow the terminal in the shell); clear_on_start: the shell clears the visible screen when it opens (default true)
sandbox: { image: "orch-sbx:py312", memory: 4g, cpus: 4 }   # optional; these are the defaults (see "Security model and limits")
repos:                                  # the ONLY source of test commands
  orch:     { path: ".", test_command: "uv run pytest -q", retest_command: "uv run pytest -q --lf" }
  practice: { path: "../orch-practice", test_command: "uv run pytest -q", retest_command: "uv run pytest -q --lf" }
```

- `env_passthrough: [NAME, ...]` on a repo adds environment variable names that workers and test runs may see. Everything else in your environment is withheld (see "Security model and limits").
- `sandbox: docker` (the default) or `sandbox: "off"` on a repo. A repo without the key is `docker`, and so is a path that is not in `config.yaml`. `off` is the only way to run without Docker; `orch doctor` and every run header show it in the warning colour. `image: NAME` on a repo uses a different sandbox image.
- `test_command` gates every commit. `retest_command` is optional and is a quick re-run tried first in repair rounds. For a `docker` repo the retest is skipped (a fresh container has no `--lf` cache), so repair rounds run only `test_command`; `orch sandbox test --retest` still runs it by hand.
- Relative repo paths resolve against the folder that holds `config.yaml`.
- If the first entry of a role hits a limit, the next entry is tried once. The entry used is shown in the live view and in `orch status`.

## Security model and limits

**The worktree is not a sandbox.** It keeps agents away from your checkout, nothing more.

- **For a `sandbox: off` repo, tests the builder writes run with your user rights.** The test command (`uv run pytest -q` and so on) executes whatever test code or `conftest.py` the builder wrote, as you, on this machine. For a `docker` repo that is no longer true: orch's own test runs, the test run in `orch merge` and the builder's and repair agent's own test call (`orch-test`, below) all run in the container, so nothing the agent wrote executes on the host before you merge. A `sandbox: off` repo keeps the host rule: its agents run `Bash(<test_command>)` on this machine, and its merge gets the same new order with the tests on a throwaway worktree on this machine and the warning in the output. The deny rules for `git`, `rm` and `pip` apply to the agent's Bash tool, not to code a test runs.
- **So only run orch on your own repos, with tasks you wrote.** Do not paste issue text, README content or web pages you do not trust into a request: a prompt injection there can make the builder write a test that does anything you can do.
- What the flags do limit: Claude workers run with `--restricted --strict-mcp-config` (file tools confined to the worktree, your settings, hooks and MCP servers ignored), Bash is allowed only for one exact command (`orch-test` on a `docker` repo, the `test_command` from `config.yaml` on an `off` repo), and workers and test runs see an allow-listed environment instead of your whole one (no API keys, tokens or cloud credentials unless you list them in `env_passthrough`). What the flags do not limit is the test process itself; on a `docker` repo the container does, on an `off` repo nothing does.
- Review the diff before `orch merge`, especially test files, `conftest.py`, CI files and anything that stops for approval.
- A real sandbox is the only complete answer. For a `docker` repo it is built (below); the `claude` process itself still runs on the host under `--restricted`, a rule inside the vendor binary that was probed once. The audit notes are in `docs/audit-fable.md`, the probes in `docs/probe-results.md`.
**Docker sandbox: Phases 2, 3 and 4 are in (code and fake tests; see the status line under "The `orch-test` shim"). orch's own test runs, the merge's test run and the agents' test call go through a container.** The plan is in `docs/sandbox-design.md` and the hand checks in `docs/sandbox-phase0.md`. For a `docker` repo, every test run orch starts (the first run of a step and every repair round) runs in a container with no network, a read-only copy of the source, no git metadata and none of your environment. What exists:

- The `sandbox` settings in `config.yaml`, with `docker` as the default and an explicit `sandbox: "off"` per repo as the only opt-out. `orch` and `practice` are now `docker`.
- **Fail closed.** For a `docker` repo, `run`, `exec`, `resume`, `approve` and `answer` stop with `Error: Docker is not running ...` (exit 2) when the engine or the image is missing. They ask Docker again every time, so a cached answer never lets a run through. There is no fallback to running unsandboxed.
- **Tests run in the container.** The worktree path is checked by `workspace._guard` right before the `docker run` is built, and is mounted read-only. The entry script copies it to a memory-backed `/work` (no `.git`, no `.venv`), so a test run cannot change the worktree.
- **A container problem is never a failed test.** After a non-zero exit orch asks the engine what happened to the container. Missing image, engine stopped mid-run, a container that never started, out of memory (`sandbox.memory`), a kill from outside or a failed source copy stop the run as `failed` with the step left `pending` (`stage: sandbox`), **no repair call is made**, and `orch resume` continues at the tests once you fixed it. A test that really fails (any other exit code), or that times out, goes to repair as before. The exit codes 96 (venv not ready) and 97 (copy failed) are reserved by the image; a test that exits with one only stops the run, it can never pass.
- **Timeouts and cancel stop the container, not just the docker CLI.** Every container carries the label `orch.run=<run id>`. On pass, fail, timeout, cancel, Ctrl-C and any exception, orch removes every container with that label (`docker rm -f`). `start`, `resume`, `approve` and `answer` also remove leftovers of the same run before the first test run, and `orch doctor` warns about containers whose run is not executing (with the exact `docker rm -f ...`); it removes nothing itself.
- **The warm step** (the only container with network) installs the project's dependencies into a named volume, once per dependency change. It never sees the worktree: it gets the run's base commit plus the dependency files you approved (`new_dependency`). A changed dependency file nobody approved stops the run before anything starts.
- Repair rounds use the same sandbox. They skip the quick retest (no `--lf` cache in a fresh container).
- `orch doctor` checks the engine, the image, leftover containers and warns for every repo that is `off`. Run headers, `orch status` and the run log show `sandbox: off` in the warning colour.
- `orch sandbox build`, `orch sandbox check` and `orch sandbox test`. `orch sandbox test --repo practice` runs the repo's tests by hand through exactly the path a real run uses (no model call). `--probe` runs them on a scratch export of `HEAD` with four planted tests that try to write outside the working copy, open a socket, read a host environment variable (a canary set in the docker CLI's own environment) and read a real host file (a canary file outside everything mounted, tried under every path spelling Docker Desktop could expose); each passes only when the attempt fails inside, so a green run means the real tests passed and all four attempts were blocked.

**The `orch-test` shim (Phase 4).** On a `docker` repo the builder's and repair agent's one allowed Bash command is `orch-test`, not the test command. Status: code and fake tests are in; the five hand checks and the one real model check are listed in `docs/sandbox-design.md` and not yet recorded.

- **What it is.** Before each builder or repair call orch writes a folder `%LOCALAPPDATA%\orch\shims\<run id>\` with a `#!/bin/sh` script `orch-test` (Git Bash, which is the agent's shell on Windows, runs it), a `ticket.json` (the command from `config.yaml`, the worktree, image and limits; env variable names only) and, later, `calls.jsonl`. The script takes no arguments and calls back into orch (`python -I -m orch.shim`), which goes through the same `sandbox.run_tests` as orch's own runs: no network, read-only source, no git, no host environment. `-I` keeps anything in the worktree off the runner's import path. The allow rule is exactly `Bash(orch-test)`; the shim folder is first on the agent's `PATH` (empty and relative entries removed) and both Bash timeout variables are set above the runner's own timeout so its cleanup always fires first.
- **The agent cannot change it.** The folder is outside the worktree and outside the repair input folder, which `--restricted` keeps the file tools to; orch checks that, and stores a hash of both files, compares them after the call and stops the step (`stage: sandbox`) if either changed, discarding that call's work. The folder is removed after every call.
- **What the agent sees.** pytest's own output and exit code. On a timeout: the output so far and exit 124. If the sandbox itself fails (engine down, out of memory, image missing, command not in the image, a dependency file changed that you have not approved), a line `ORCH SANDBOX ERROR: ...` with an instruction to stop and set `blocked`, exit 75 (127 when the command is not in the image).
- **Only the runner's records count.** orch decides "the sandbox failed" from `calls.jsonl`, which only the runner writes, never from the agent's report or from what a test prints. A test that prints `ORCH SANDBOX ERROR` and exits 1 is a failed test and goes to repair. A `blocked` report plus a recorded sandbox problem stops the run as `failed` (`stage: sandbox`) instead of asking you a question you cannot answer.
- **Environment check.** Before each call orch runs the container once with `true` so the venv volume is prepared first (the only network use, as before). If that fails, the run stops before the agent is called and no quota is spent. A changed `pyproject.toml` or `uv.lock` inside a call is never prepared for the agent; it gets the dependency message.
- **Cleanup.** The runner removes only its own containers. After every call (also a crash, Ctrl-C or cancel) orch removes every container of the run by label and deletes the shim folder.
- **Still true.** The `claude` process runs on the host. Test output is still untrusted text for the next agent call.

`orch merge` (Phase 3) now tests the merge result first: `git merge-tree --write-tree` and `git commit-tree` build the candidate commit without touching your checkout, the tests run in the container on a throwaway worktree of it (mounted read-only, no network, repo hooks off), and `git merge --ff-only` moves your branch only if they pass. A failing, timed-out or unrunnable test run leaves your branch and files as they were; the full output is in `<run folder>/merge-tests.txt`. After a pass the code is in your checkout, so your own `uv run pytest`, editor and Claude sessions run it with your rights (the `executes_later` stop and your review of `orch diff` are the gate). The merge needs git 2.38 or newer (`orch doctor` checks); it holds the run's lock, so a run in use cannot be merged. Known limits: tests run on Linux, so Windows-only code paths are not gated; the editable install is made from the base commit, so a step that adds a new top-level package in a flat (non-`src/`) layout may need a re-warm; a container escape would reach the Docker Desktop VM.

## Safety model

| Guard or stop | What it does |
|---|---|
| Worktrees only | Agents edit a git worktree under `%LOCALAPPDATA%\orch\wt\<repo>\<run>` on branch `orch/<run>`, outside your checkout. Your main checkout stays clean. |
| Path guards | `reset --hard`, `clean`, `commit` and `worktree remove` refuse any path that is not a linked worktree under that root, whose `.git` file does not point at its own worktree folder, or (for commit and reset) that is not on the run's branch. |
| HEAD pinned per step | If HEAD or the branch moves during a step (an agent ran `git commit` or `reset`), the step stops with `git_state_changed` instead of passing with an empty diff. |
| No repo hooks | orch's own `git commit`, `git worktree add` and `git merge --ff-only` run with `core.hooksPath` pointed at an empty folder and fsmonitor off, so a hook the builder edited never runs. |
| Read-only roles | Laplace and Loschmidt run claude with `--tools Read,Grep,Glob` and no prompts. Brillouin and agy run `--mode plan --sandbox`. agy reviews only if `allow_agy_reviewer: true`. |
| Limited builder | Maxwell and Descartes get Edit and Write confined to the worktree (`--restricted`), and Bash only for one exact command: `orch-test` (runs the tests in the container) on a `docker` repo, the configured test command on an `off` repo (no trailing wildcard, so pytest flags cannot be appended). `git`, `uv add`, `pip`, `rm` and `del` are also denied. |
| Test command from config only | The plan's `test_command` is never used. `orch` runs the tests itself and trusts the exit code, not an agent's claim. |
| Approval stop: protected paths | Changing `.env*`, `*.pem`, `*.key`, `*.pfx`, `*.p12`, `id_rsa*`, `.npmrc`, or a path with the whole word secret, credential, token, password, auth or payment stops the step (`touches_auth_payments_secrets_env`). |
| Approval stop: files that run later | `.claude/**`, `CLAUDE.md`, `AGENTS.md`, `.mcp.json`, CI workflows, git hook folders, `Makefile`, `conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`, `.gitattributes` and `.gitmodules` stop the step (`executes_later`). |
| Approval stop: dependencies | `pyproject.toml`, `uv.lock`, `requirements*.txt`, `package.json` and its lock files, `composer.json` and `composer.lock` stop the step (`new_dependency`). |
| Approval stop: migrations | Files under `migrations/` or `alembic/` stop the step (`db_migration_or_schema`). |
| Approval stop: orch editing itself | When the target repo is orch, `config.yaml` and `src/orch/**` stop the step (`self_hosting`). |
| Approval stop: removed tests | Deleting a test file or a test function stops the step (`tests_removed`). |
| Approval stop: repairs used up | Tests still failing after 3 repair rounds stop the step. Plain approve is refused. Use `approve --retry` or `reject`. |
| Approval stop: questions | A planner or builder question (`needs_input`) waits for `orch answer`. |
| Approval stop: no agent left | Both agents rate limited pauses the run. |
| Approvals are per file | Approving covers only the flagged files and rules. A new flagged item stops again. (Content-bound approvals are still to do.) |
| Nothing failing is committed | Failing tests are never committed. With review on, nothing is committed unreviewed. |
| Never pushes | `merge` is local only. It refuses on a dirty tree, a detached HEAD, a conflict, or main or master without `--allow-main`. |
| Credentials | `orch` never reads OAuth tokens or credential files. Children get an allow-listed environment, and `ANTHROPIC_*` is always removed. |
| Rate limits | Detected only from stderr and the CLIs' structured error fields, never from model text or tool output. |

## Cost

Each real call carries a large fixed system prompt, so even a tiny prompt costs about 13k to 24k tokens of plan quota. These numbers come from the real runs in `docs/`. Tokens include cache reads and writes.

| Call | Demon | Model | Tokens |
|---|---|---|---|
| `ask` "Reply PONG" | none | claude sonnet | 23,757 |
| `ask` "Reply PONG" | none | agy default | 13,268 |
| Plan (reads the repo) | Laplace | claude opus | 44,761 to 87,485 |
| Build, one step | Maxwell | claude sonnet | 74,019 to 120,257 |
| Review, one diff | Loschmidt | claude opus | 26,703 to 86,257 |
| Repair round (resumed session) | Descartes | claude sonnet | 71,413 to 129,722 |
| Scout | Brillouin | agy default | not measured in a real run |

Whole runs: a one-step run with review and no repair used 145,656 tokens (delete a function and its tests) or 284,515 tokens (add a flag). A one-step run with one repair round used 246,833 tokens. Use `orch usage` for your own totals, and keep experiments tiny.

## Roadmap

Phases 0 to 5 are done: spike, adapters, planner, isolated execution, review and repair, router with cooldowns, live view and docs. The full plan, the decisions that changed along the way, and the list of next ideas are in [docs/PLAN.md](docs/PLAN.md). Phase notes with real-run results and untested items are in `docs/phase0-findings.md` to `docs/phase5b-notes.md`.

- **Phase 6, UI and UX:** 6a (screens, theme, doctor) is done. 6b (the shell) is half built: the prompt, the read-only commands and completion work, running a task from the shell comes next (see [docs/phase6b-notes.md](docs/phase6b-notes.md)).
- Later ideas: capture real rate-limit messages, an MCP server, parallel independent steps, cleaning old worktrees, and a second target repo.

---

<div align="center">

Firmamentum v1 is kept as the git tag `v1-qwen-runpod`. Built with [Claude Code](https://claude.com/claude-code).

</div>
