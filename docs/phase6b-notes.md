# Phase 6b notes: the interactive shell, build steps 1 to 4

22 Nov 2026 · branch `v2` · plan: `docs/phase6b-plan.md` (see "Changes after the sandbox work and building steps 1 to 4").
Built with fakes only. **No real `claude` or `agy` call was made, and nothing in the shell can make one yet** (the commands that
could are still stubs). The full suite (`uv run pytest -q -n 4`) was green before each commit: 886 tests before, 1133 after.
The one-shot CLI output did not change (the 76 goldens in `tests/golden/` were untouched).

## What was built, one commit per item

| # | Commit | What it added |
| --- | --- | --- |
| 1 | `prompt_toolkit` | `prompt_toolkit>=3.0,<4` (3.0.53) and its `wcwidth` (0.9.5). The only new dependencies. |
| 2 | Skeleton | `src/orch/shell/` (`loop.py`, `state.py`). `orch` in a terminal and `orch shell` open a prompt; stdin or stdout not a terminal, or `ORCH_NO_SHELL=1`, still prints the home screen. History in `%LOCALAPPDATA%\orch\shell_history`, capped at 5,000 lines when opened. `\` at the end of a line continues. `home.render_home(..., shell=True)` shows slash-command examples. |
| 3 | `ShellConsole` | `console.py`: rich to ANSI with the *current* theme, written through prompt_toolkit. Control characters in any text become `^X` (M12). A test greps the shell package for direct printing. |
| 4 | Idle toolbar | `toolbar.py` (pure `toolbar_text`) and `ShellSession.glance()` (numbers cached 30 s, refreshed after every command). No background colour (`noreverse`). |
| 5 | Data out of `cli.py` | `report.py` (status table, runs, usage, cooldown lines) and `services.run_list/stored_plan/parse_window/usage_report/cooldown_list/cooldown_clear/version_info/sandbox_check`. The one-shot commands only print. Goldens unchanged. |
| 6 | Parser | `parse.py` (`parse_line` gives `Command`, `Task`, `Empty` or `ParseError`) and the registry types. |
| 7 | Table and session commands | `registry.COMMANDS`, `dispatch.py`, `shell.json`. `/help /exit /clear /repo /use /model /theme /ascii`. |
| 8 | Quick commands | `quick.py`: `/status /runs /show /diff /clean /usage /cooldowns /doctor /version /sandbox check`. |
| 9 | Completion | `complete.py` (`OrchCompleter`) and auto-suggest from history. |

## Decisions worth knowing

- **Repo at launch.** The configured repo the current folder is in (a subfolder counts; the deepest repo wins when they nest).
  Only when the folder is in no configured repo, the repo remembered in `shell.json`, if it still resolves. Else the folder.
  The prompt and the toolbar always show the repo. The remembered theme is applied unless `--theme` or `ORCH_THEME` chose one.
  Model overrides are never saved.
- **Parsing.** A quote groups words only at the start of a word, and a backslash is not an escape. So `fix the user's login`
  stays as typed and `C:\work\x` is a path. An unclosed quote at the start of a word is an error. Free text is kept verbatim.
- **Rich joins Text objects on one line**, so `ShellConsole.print` prints each item separately. Every rendered segment goes
  through `safe()`, including renderables orch built itself (the run header holds step titles from a plan). Rich itself drops a
  BEL from a `Text`.
- **`/status` writes the next steps as slash commands** (`/approve s2`). `/approve`, `/reject` and `/answer` take no run, so for
  a run that is not the current one the line says `/use <run>, then /approve s2`. `--repo` is added only for a repo that is not
  the session's. The one-shot text (`orch approve ...`) is unchanged.
- **Completion** reads run lists and step lists from disk at most every 3 s, and a failing read gives no suggestions rather than
  an error. `/approve` and `/reject` offer steps in `awaiting_approval`, `/answer` steps in `needs_input`, `/diff --step` all steps.
- **The sandbox** state shows in the toolbar from `config.yaml` alone (`sandbox: off`); the shell never probes Docker while idle.
- `Session` gained `set_ascii()` and `theme_chosen`.

## Tests

`tests/shell_helpers.py` (tmp config, a `Rig` that parses and dispatches with a captured console, `drive()` for the real loop
over a pipe with a dummy output, and a `no_real_cli` fixture that makes both real adapters raise). New files:
`test_shell_{loop,cli,console,toolbar,parse,registry,dispatch,quick,complete}.py` and `test_report.py`. `test_shell_registry.py`
checks that every flag of a slash command exists on its one-shot twin. None makes a git repo, so none is marked `slow`. One test
(the right arrow accepting a suggestion) needs input to arrive in steps and sleeps about 1.5 s; it runs in the `timing` group.

## Not verified (hand checks in Windows Terminal, no model call)

1. `uv run orch`: home screen, then the prompt and toolbar; `uv run orch --theme light`; `uv run orch --ascii`.
2. The toolbar has no background colour in dark and light, and does not flicker while typing.
3. The same in the old PowerShell 5.1 console (ANSI goes through prompt_toolkit's Win32 output there; never run).
4. `uv run orch | more` and `$env:ORCH_NO_SHELL=1; uv run orch` print the home screen; `uv run orch shell | more` exits 2.
5. Tab menu look (dim descriptions) for `/`, `/status `, `/approve `, `/run x --model `, `/run x --hidden-tests C:\`; grey ghost text
   from history and the right arrow.
6. Ctrl-C clears a typed line; Ctrl-D leaves; Esc closes the menu; a pasted multi-line text arrives as one line (bracketed paste).
7. `/repo`, `/repo practice`, `/theme light`, leave, start again from a folder outside any repo: the repo and theme come back.
   Start from inside `C:\projects\orch-practice`: that repo wins.
8. `/status`, `/runs`, `/usage --window 5h`, `/cooldowns`, `/doctor` (not `--live`), `/version`, `/diff`, `/sandbox check` on a real run.
9. `/clear` clears the screen but not the history.
10. History survives a restart and stays under 5,000 lines.

Next: build steps 5 and 6 of the plan, now "run controller" (`/plan /run /exec /resume /approve /answer /reject /merge /ask
/stop /sandbox test`), which is where the first real quota use in the shell becomes possible.
