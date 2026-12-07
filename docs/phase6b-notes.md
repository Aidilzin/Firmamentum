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

# Look and feel pass (before the run controller)

22 Nov 2026 · seven commits, `Look 1/7` to `Look 7/7`. Fakes only, no model call. The full suite was green before each commit
(1140, 1147, 1159, 1171, 1186, 1192 tests) and `tests/golden/` was never touched: the one-shot home screen is unchanged.

| # | What it added |
| --- | --- |
| 1 | `theme.py`: `BOXES` (rounded, square, ascii), `SPINNER_FRAMES`, `PROMPT_MARK`, `Theme.box()/prompt_mark()/spinner(i)`, `Theme.rounded` and `console_has_rounded_corners(env, platform)` (False only on win32 with neither `WT_SESSION` nor `TERM_PROGRAM`). |
| 2 | `shell/welcome.py`: the framed card (rich `Panel`, width capped at 64, no border under 60 columns). The shell prints it instead of the home screen; `render_home(shell=True)` and its test are gone. |
| 3 | `shell/frame.py` (`round_frame`, the theme's corners), `status_row` and `Activity` in `toolbar.py`, `ShellSession.activity`. `toolbar_text` still exists and shares its groups with the status row. |
| 4 | `shell/inputbox.py`: one inline `Application` per line (`erase_when_done`), replacing both `PromptSession`s (the `[y/N]` question uses the same box with its text as the frame title). `ShellConsole.echo` and `.demon`; `run_shell(echo_write=)` so tests can tell echoes from output. |
| 5 | `shell/menu.py` (pure rows and ordering), the key rules in `inputbox.py`, `Spec.needs_argument`. |
| 6 | Fallback tests (square corners, ASCII, NO_COLOR, narrow, tiny). |

## Decisions worth knowing

- **Enter on a highlighted command name** (changed after the first plan): a command with no required argument runs at once; one
  with a required argument (`needs_argument`: a required positional, or free text at the end, which covers `/answer`) is filled
  in with a trailing space and waits. If the full name is already typed, Enter runs it as typed, so `/run` gives "needs task"
  instead of becoming `/runs`. Argument menus keep the first rule: nothing is highlighted until you move; Enter then fills the
  item in and waits, and a second Enter runs.
- **Menu order**: exact match first, then read-only commands, then `run` commands and `/clean`, each in table order. Without this
  `/st` would run `/stop` (it is earlier in the table). The completer itself is unchanged.
- **The highlight never edits the buffer.** The menu keeps its own selected index and reads `buffer.complete_state`, so history
  arrows and Esc cannot leave half-completed text.
- **Rows under the box are reserved** (8) the way `PromptSession` reserves them, so the menu can open without the terminal
  scrolling. The box therefore sits a few rows above the bottom while you type. Hand check 4 decides if that looks right.
- **The echo cannot show a trailing space** (rich trims line ends), so `/status ` is echoed as `/status`.
- **A bug that cost time**: an exception inside a key handler is swallowed by prompt_toolkit's "Press ENTER" prompt, and
  `patch_stdout` hides stderr, so the loop just waits. Debug by writing to a file.
- `tests/shell_helpers.py` gained `render_container` (draw a container with no terminal), `type_into_box` (type into one real box
  on a pipe and copy its screen) and `drive(echoes=)`. Key tests wait 0.3 to 0.9 s between steps because completions arrive
  asynchronously and a lone Esc waits for `ttimeoutlen`; they take 1 to 2 s each.

## Hand checks (Windows Terminal first, then the PowerShell 5.1 console; no model call)

(The first list below is from the look and feel pass; the lists for the follow-ups and `orch -c` come after the sections that describe them.)

1. `uv run orch`: the card, the box at the bottom, the status row. Also `--theme light`, `--ascii`, `$env:NO_COLOR=1`.
2. Type `/`: the menu opens under the box; up and down, Tab, Enter, Esc. Try `/st` Enter (runs `/status`), `/an` Enter (stays as
   `/answer `), `/run` Enter ("needs task"), `/exit` Enter. Then `/status ` and the run-id menu.
3. After Enter the box vanishes and `› line` plus the output stay in scrollback; scroll up; `/clear` still works.
4. The box with the menu closed and open at the very last terminal row: no jumping, no stray blank rows, no flicker while typing.
5. Resize under 60 columns and back, while idle and with the menu open.
6. Grey history text and the right arrow; Ctrl-C clears; Ctrl-D leaves; a pasted multi-line text (what arrives?).
7. PowerShell 5.1 console: square corners shown? glyphs or the ASCII fallback? colours? Does the inline box redraw cleanly?
8. `/ascii on` and `/theme light` change the next box at once. A `[y/N]` question (`/doctor --live`, answer `n`) shows the
   question in the frame's top edge and leaves `question [y/N] n` in scrollback.

# Follow-ups after the first hand checks, and `orch -c`

26 Nov 2026 · commits `Fix 1` to `Fix 3`, follow-ups a and b, `Continue 1/4` to `4/4`. Fakes only.

- **Clear on launch** (`ui.clear_on_start`, default true): `ESC[2J ESC[H`, never `ESC[3J`, so the scrollback is not touched on purpose.
  On the legacy Win32 console API (not Windows Terminal) prompt_toolkit's own clear is used, which clears that console's whole buffer.
- **Closing line**: `orch closed · N commands · last run <id> <status>`, printed after the transcript is closed so it is not saved.
- **ASCII mode** has no U+00B7: `Theme.dot`. A test fails if a golden holds any non-ASCII character.
- **Background detection** (`termbg.py`): OSC 11, 0.25 s, only in the interactive shell, only when no theme is set. The input is drained
  afterwards (a 0.05 s settle after a timeout, 0.01 s of quiet after an answer) so a late answer is not typed into the box. Skipped in
  the classic PowerShell 5.1 console (same test as square corners), with `NO_COLOR`, with `TERM=dumb`, and without a terminal.
- **Transcripts** (`shell/transcript.py`, `shell/resume.py`): see the README, "Continuing a session". Decisions worth knowing:
  - the repo is the first line of each file, so "this repo's newest session" needs no index; a `/repo` switch starts a new file;
  - names are `<UTC start>-<seq>-<pid>.jsonl`; the sequence number stopped two transcripts started in the same second from
    overwriting each other (found by a test, and it would have lost a session after a quick `/repo`);
  - `--continue` copies the lines it shows into the new transcript, so chains of continued sessions keep their history;
  - the notice and the replay are written without being recorded; the closing line is not recorded;
  - `ShellConsole.demon` is never recorded (agent text); `ShellConsole.private(placeholder)` is how `/diff` and `/show` keep their
    bodies out; the run controller must use it for anything that can hold repo content;
  - a transcript that cannot be written never stops the shell.

## Hand checks for the follow-ups and `orch -c`

1. Launch in Windows Terminal: the card starts on the top line, and scrolling up still shows what was there before.
2. `/exit`: one dim line `orch closed ...` and no screen clear. Same with Ctrl-D.
3. `orch --theme light` on a dark terminal prints the warning once; with no theme set, the shell picks the terminal's own. Check that
   nothing the terminal answered shows up in the input box, in Windows Terminal and in the PowerShell 5.1 window (no query is sent there).
4. In a configured repo: run a few commands, `/exit`, then `orch -c`: the last lines are shown dim under a `-- resumed ... --` line, the
   repo and run are as before. Do it again to see the chain keep the older lines.
5. From a folder outside every repo: `orch -c` names the repo it picked and moves to it.
6. `orch -c` in a repo with no earlier session says so and starts normally. `orch -c status` and `orch -c | more` behave as documented.
7. Look at a file in `%LOCALAPPDATA%\orch\transcripts` after a session that used `/answer`, `/show` and a pasted token: no text of the
   answer, `(plan not stored)`, `[redacted]`.
8. `/forget` asks, deletes, and the shell keeps working; `ui.keep_transcript: false` makes `orch -c` say transcripts are off.


# Run controller (the rest of 6b, commits 10 to 20)

Built with fakes only: no real `claude`, `agy` or Docker call was made. Every commit had the full suite green through the commit hook
(`.claude/hooks/pre_commit_tests.py`, which runs `uv run pytest -q -n 4` before any `git commit`). Real-terminal tests (`tests/tty/`,
pywinpty ConPTY 100x30, pyte screen, goldens in `tests/golden/tty/`) cover what a pipe cannot: the status row, the tab title, Esc,
Ctrl-C, the queue and the pause. The one real `/ask` check (commit 21) was not done.

## What was built

- **10 atomic writes**: `runs.atomic_write` (temp file, `os.replace`, retry on `PermissionError`) for `meta.json`, `plan.json`,
  `planner_raw.json`, `scout.md` and the `request.md` rewrite; an injected half-write leaves the old file byte-identical.
- **11 services**: `ask`, `sandbox_test`, `answer_target`, `waiting_step`, `run_preview`; `report.merge_lines/ask_lines/sandbox_test_lines`;
  the one-shot commands use them (their 76 goldens did not change).
- **12-13 controller and box**: one daemon worker per job writes only to an `EventBuffer`; the main thread pumps every 100 ms from a
  background task of the box app and prints above the box through `in_terminal`. Status row in three widths (full >= 100 columns,
  compact 60-99, minimal < 60) with states working, stopping, needs you, plus the queue count. prompt_toolkit reports one column fewer
  than the window on Windows, so the width thresholds are 99 and 59 (found by a tty test).
- **14-16 commands**: `shell/runcmds.py`. Preview and question first, refusals before the question, one job at a time. Free text asks
  `[r]un [p]lan [N]o`, so history, a stray Enter or a paste can never start a run.
- **17 stopping**, **18 busy input**, **19 pauses**: see the README, "Running work".

## Decisions worth knowing

- **Threads.** The worker never prints and never touches prompt_toolkit; the terminal event is stored before the "ended" flag is set, so
  drained events always precede the outcome. A full buffer drops notes and phase changes first, never a terminal event. The worker is a
  daemon so the third Ctrl-C can leave even when a child hangs.
- **Third Ctrl-C** kills every live child tree (`process.kill_all_live`, a registry of the `Popen`s `run_process` started, killed with
  `taskkill /T /F`), waits at most 5 s for the worker, prints `Left at once` and exits 130. A grandchild is covered (tested with a real
  stubborn child and grandchild). A Docker container whose `docker` CLI was killed is only removed if the worker gets to its own cleanup:
  check `docker ps` after a third Ctrl-C.
- **Esc** is `eager`, only bound when a job is active, the line is empty, no menu is open and no history search is running;
  `ttimeoutlen` is 0.05 s while a job works.
- **Queue and refusals.** Commands that act on a run's state are refused rather than queued, because running them later, unseen, could
  approve or merge something you never looked at. A queued line keeps its own question. Stopping a run keeps the queue instead of
  running it.
- **`/status` during a run** reads the controller's last event, never `meta.json` (a test makes `load_meta` raise).
- **Pause** is kept apart from the working activity (`ShellSession.pause`, tied to the run id), so it does not make the box redraw
  every 150 ms. The bell goes through `ShellConsole.bell` (real: `Output.bell()`), once per pause.
- **Agent text and test output** are never recorded in the transcript (`demon` and `private`), as before.
- `tests/tty/launch.py` selects a fake adapter with `ORCH_TTY_FAKE` (`block`, `stubborn`, `ask`); no process, no Docker.

## Hand checks the harness cannot cover (Windows Terminal, then the PowerShell 5.1 window)

1. The bell: it is only counted in tests. Hear it once when a real run stops for approval (and not for done, failed or cancelled).
2. A real stop on `orch-practice` with real `claude` and `agy` children: Esc, then `/resume`; Ctrl-C three times, then
   `Get-Process claude,agy,docker -ErrorAction SilentlyContinue` and `docker ps` show nothing orch started, and `/status` after a
   relaunch is not `executing`.
3. Resizing a live window under 100 and under 60 columns during a run; the tab title in the real tab strip; Esc latency over a slow
   (SSH or remote) terminal.
4. Light and dark real terminals for `/theme mono` and `/theme high-contrast`; `ui.reduced_motion`.
5. Ctrl+G with real Windows 11 Notepad and with `code --wait`; Ctrl+J and Enter in both consoles (some terminals send `\n` for Enter).
6. A real sandboxed `/run` (Docker containers, real tests, real reviewer) and `/merge`: the fakes prove the flow, not the models.
7. The real `/ask --agent claude --model sonnet Reply PONG` (commit 21, not done): a real child is spawned from the worker with
   `ANTHROPIC_*` removed, the reply prints above the box and `5h` in the status row moves.

## Ctrl+R preview (fixed)

While searching, the box showed its placeholder instead of the match being previewed. The cause was not the placeholder: prompt_toolkit's `BufferControl` has `preview_search=False` by default (`PromptSession` turns it on), so the control kept drawing the old, empty buffer. The box now sets `preview_search=True`; the `search_row` golden shows `› /status` while the search row says `I-search backward: sta`.
