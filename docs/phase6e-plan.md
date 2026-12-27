# Phase 6e plan: full-screen mode

Approved on 28 December 2026 with the defaults below. Inline stays the default until the user approves the switch (commit 19).
Commits 1 to 10b are built first; then the work stops so the user can try it. The trial this rests on is described in `PLAN.md`.

**New findings since the trial**
- **Ctrl+Break** kills orch at once and leaves the terminal stuck on the alternate screen. orch must handle it.
- **Stuck loop:** the first two Ctrl-C presses are never read, so the third must also set the job's cancel flag. Otherwise the worker may start another call.
- **Shared session data:** `Session` builds its theme and config only when asked. If two threads ask, a run could use an old model setting, so the drawing thread must never read it.
- **Shared console:** `git`, `docker` and tests with the sandbox off still use orch's own console, so they could change its title or key mode.

## 1. Decisions at a glance

| Topic | Default |
| --- | --- |
| Choosing the mode | `ui.screen: inline` or `full`; `--fullscreen` and `--inline` win over it. They work with `orch`, `orch shell` and `-c` |
| Drawing | Only the main thread draws |
| Shared data | Only the loop thread writes it |
| Selecting text | orch takes the mouse; **Shift+drag** selects |
| New output while scrolled up | The view stays still; a bar shows how much is new |
| Pressing Enter | A submitted line jumps to the newest line. Enter with an empty box never moves the view |
| Slash menu | Opens above the box, so the box never moves |
| `?` cheat sheet | Fills the pane until `?` or Esc |
| Sections | Open while working, fold when they end well, stay open if they fail |
| Ctrl+O | Opens all sections if any is folded, else folds all; a click changes one |
| Limits | 2,000 blocks, 8 million characters, 20,000 cached rows, under 50 MB in total. A dim top line says when older output was dropped. An open question and a section still working are never dropped; a section keeps its newest 500 calls and says how many it dropped |
| Typing speed | Half of all keys drawn within 30 ms, 95% within 60 ms, at 2,000 blocks |

**Selecting and copying**

| Option | Good | Bad |
| --- | --- | --- |
| A. Do not take the mouse | Plain drag selects | No wheel scrolling; the wheel would probably move through your command history |
| **B. Take the mouse, Shift+drag selects (recommended)** | Wheel and clicks work; the terminal does the copying | You must hold Shift; right-click paste also needs Shift |
| C. orch does its own selection, as Claude Code does | Plain drag works | Much more code, and clipboard handling |

With B, a plain drag shows the hint `Shift+drag selects, Enter copies`. `ui.mouse: false` gives you A, with the wheel turned off.

**Falling back to inline.** orch prints one dim line saying why, when:
- `TERM=dumb`, or the console has no escape sequences;
- the window is under 30 columns or 10 rows at launch;
- full-screen fails before its first frame;
- it is the classic PowerShell window (`--fullscreen` forces it there).

Pipes, scripts and one-shot commands never reach this code.

## 2. Threads and data

| Thread | Owns |
| --- | --- |
| **Main ("screen")** | The app, keys, typed text, scroll position, folds, cached rows, all terminal output |
| **Loop** (daemon) | `ShellLoop`, `Session`, the run controller, the transcript file, and all writes to the block log |
| **Worker** | Its event buffer only, as now |

They exchange data in three ways:
1. **Block log:** the loop adds whole blocks under a short lock. The screen copies the list for each draw. Nobody draws or does file work while holding the lock.
2. **State record:** one frozen record (theme, status numbers, activity, open question, completion data), replaced in one step.
3. **Inbox:** lines, answers, Esc and Ctrl-C go to the loop as messages. `tick()` and the stop keys still run only while `read()` waits.

**Safety rules**
- An answer counts only if it was typed into that question. A line typed earlier stays a line and can never approve anything.
- Blocks store cleaned text and its meaning, not colours. That is what lets `/theme` and `/ascii` restyle old output.
- Agent words and tool results never enter the log. Plans and `/ask` replies still show but are not recorded, as now.

**Speed.** Only visible blocks are drawn, and long text is stored in pieces of 200 lines.

| Measured | Result |
| --- | --- |
| Draw all 2,000 blocks | 0.63 s |
| Redraw one screen after a resize or `/theme` | about 2 ms |
| One key to the screen in the prototype, at 2,000 and 50,000 blocks | about 24 ms |
| 50,000 lines as one block | 3.2 s |
| One 200-line piece | 11 ms |

**Resize.** Every 0.1 s the screen compares the window with the size it last drew. This also catches the resize missed just after start. If you are scrolled up, the same block stays at the top.

**Leaving**

| How | What happens |
| --- | --- |
| `/exit`, Ctrl-D | The loop closes the transcript, the terminal comes back, then one closing line |
| Error in either thread | The terminal comes back first, then the same error output as today, code 1 |
| Third Ctrl-C, Ctrl+Break | The screen thread sets the cancel flag, signals the children to end, restores the terminal within 0.5 s, prints `Stopping, cleaning up (up to 5 s). Ctrl-C again to quit now.`, then waits, cleans up and exits 130, without asking the loop. A fourth press exits at once, also 130 |

- After a third Ctrl-C, orch spends at most 5 s saving the step and removing containers. The next start removes any that are left.
- A guard saves the title, cursor and console modes before the app starts, and puts them back on every route.
- git gets up to 2 s to finish after a Ctrl-C, because a killed git can leave an `index.lock`; then it and its children are killed. A lock that is left is named, not deleted. A fourth press skips the wait.
- During a command like `/doctor`, the first Ctrl-C ends the child it waits for. A thread cannot be interrupted the way inline is.

**Children.** git, docker and test children get a hidden console, closed stdin and a job that ends their whole tree. The Ctrl+G
editor keeps the real console. Nothing may wait for input nobody can see: git's terminal prompt, the SSH prompt and the credential
manager are turned off, and `git commit` has a 60 s limit whose message names signing as the likely cause.

**When the loop thread fails**, the screen must never look normal:
- It dies: the terminal comes back, the error is shown, exit code 1.
- It is busy with a command: the status row shows `running /doctor · 0:12`.
- No sign of life for 2 s with no command running: `! orch is not answering · 0:05 · Ctrl-C 3 times to quit`. The demon's clock and
  animation stop, and typed lines show as waiting.

## 3. Mockups

Status rows and menus come from orch's real code. Empty rows are left out.

### 110 columns

```text
IDLE
╭──────────────────────────────────────────────────────────────╮
│ ✦ orch · Firmamentum v2                                      │
│                                                              │
│ repo     practice  C:\projects\orch-practice                 │
│ sandbox  docker                                              │
│ 5h       38.1k tokens                                        │
│                                                              │
│ ✦ Laplace  ◎ Brillouin  ◆ Maxwell  ↺ Loschmidt  ✚ Descartes  │
│                                                              │
│ /help for commands                                           │
╰──────────────────────────────────────────────────────────────╯
╭───────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                                                     │
╰───────────────────────────────────────────────────────────────────────────────────────────────────────────╯
  / commands · ↑ history · Ctrl-D exit       repo practice · run 20261228T1015 done · 5h 38k · cooldowns none

RUNNING
s2: use it in the title code
  ▾ ◆ Maxwell s2 · 5 calls · 0:23
      Read src/practice/text.py
      Grep def slug
      Read tests/test_text.py
      Write src/practice/slug.py
      Edit src/practice/slug.py
╭───────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                                                     │
╰───────────────────────────────────────────────────────────────────────────────────────────────────────────╯
  ✦ Maxwell forging s2 · Edit src/practice/slug.py · 2/3 · 1:23 · Esc stop             repo practice · 5h 61k

SCROLLED UP
     files: src/practice/text.py
  ▸ ✦ Laplace plan · 4 calls · 0:31 · ✓ done
s1: add the helper
  ▸ ◆ Maxwell s1 · 14 calls · 1:12 · ✓ done
── ↓ 14 new below · Ctrl+End jumps to the newest ────────────────────────────────────────────────────────────
╭───────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                                                     │
╰───────────────────────────────────────────────────────────────────────────────────────────────────────────╯
  ✦ Maxwell forging s2 · Edit src/practice/slug.py · 2/3 · 1:23 · Esc stop             repo practice · 5h 61k

FOLDED
  ▸ ✦ Laplace plan · 4 calls · 0:31 · ✓ done
s1: add the helper
  ▸ ◆ Maxwell s1 · 14 calls · 1:12 · ✓ done
  ▸ ↺ Loschmidt s1 · 3 calls · 0:22 · ✓ done
s1: done, committed 4be19c02
s2: use it in the title code
  ▸ ◆ Maxwell s2 · 5 calls · 0:23 · working
╭───────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                                                     │
╰───────────────────────────────────────────────────────────────────────────────────────────────────────────╯
  ✦ Maxwell forging s2 · Edit src/practice/slug.py · 2/3 · 1:23 · Esc stop             repo practice · 5h 61k

NEEDS APPROVAL
  ▸ ◆ Maxwell s2 · 9 calls · 1:40 · ✓ done
Result: awaiting_approval (s2)
s2 changed a protected file: pyproject.toml
Next: /approve s2
› /approve
╭ Approve s2 and continue the run? This uses plan quota. [y/N] ─────────────────────────────────────────────╮
│ ›                                                                                                         │
╰───────────────────────────────────────────────────────────────────────────────────────────────────────────╯
  ! needs you: approve s2 · /approve             repo practice · run 20261228T1015 awaiting_approval · 5h 61k

SLASH MENU
  ▸ ↺ Loschmidt s1 · 3 calls · 0:22 · ✓ done
  ▸ ◆ Maxwell s2 · 9 calls · 1:40 · ✓ done
Result: done
  › /status   the full status of a run
    /show     a stored plan
    /sandbox  the Docker sandbox: check, or test by hand
    /stop     stop the active run
╭───────────────────────────────────────────────────────────────────────────────────────────────────────────╮
│ › /s                                                                                                      │
╰───────────────────────────────────────────────────────────────────────────────────────────────────────────╯
  / commands · ↑ history · Ctrl-D exit       repo practice · run 20261228T1015 done · 5h 61k · cooldowns none
```

### 80 columns

```text
IDLE
╭──────────────────────────────────────────────────────────────╮
│ ✦ orch · Firmamentum v2                                      │
│                                                              │
│ repo     practice  C:\projects\orch-practice                 │
│ sandbox  docker                                              │
│ 5h       38.1k tokens                                        │
│                                                              │
│ ✦ Laplace  ◎ Brillouin  ◆ Maxwell  ↺ Loschmidt  ✚ Descartes  │
│                                                              │
│ /help for commands                                           │
╰──────────────────────────────────────────────────────────────╯
╭─────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                       │
╰─────────────────────────────────────────────────────────────────────────────╯
  / commands · ↑ history · Ctrl-D exit   repo practice · run 20261228T1015 done

RUNNING
s2: use it in the title code
  ▾ ◆ Maxwell s2 · 5 calls · 0:23
      Read src/practice/text.py
      Grep def slug
      Read tests/test_text.py
      Write src/practice/slug.py
      Edit src/practice/slug.py
╭─────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                       │
╰─────────────────────────────────────────────────────────────────────────────╯
  ✦ Maxwell forging s2 · 2/3 · 1:23                               repo practice

SCROLLED UP
     files: src/practice/text.py
  ▸ ✦ Laplace plan · 4 calls · 0:31 · ✓ done
s1: add the helper
  ▸ ◆ Maxwell s1 · 14 calls · 1:12 · ✓ done
── ↓ 14 new below · Ctrl+End jumps to the newest ──────────────────────────────
╭─────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                       │
╰─────────────────────────────────────────────────────────────────────────────╯
  ✦ Maxwell forging s2 · 2/3 · 1:23                               repo practice

FOLDED
  ▸ ✦ Laplace plan · 4 calls · 0:31 · ✓ done
s1: add the helper
  ▸ ◆ Maxwell s1 · 14 calls · 1:12 · ✓ done
  ▸ ↺ Loschmidt s1 · 3 calls · 0:22 · ✓ done
s1: done, committed 4be19c02
s2: use it in the title code
  ▸ ◆ Maxwell s2 · 5 calls · 0:23 · working
╭─────────────────────────────────────────────────────────────────────────────╮
│ › type / for commands                                                       │
╰─────────────────────────────────────────────────────────────────────────────╯
  ✦ Maxwell forging s2 · 2/3 · 1:23                               repo practice

NEEDS APPROVAL
  ▸ ◆ Maxwell s2 · 9 calls · 1:40 · ✓ done
Result: awaiting_approval (s2)
s2 changed a protected file: pyproject.toml
Next: /approve s2
› /approve
╭ Approve s2 and continue the run? This uses plan quota. [y/N] ───────────────╮
│ ›                                                                           │
╰─────────────────────────────────────────────────────────────────────────────╯
  ! needs you s2                                                  repo practice

SLASH MENU
  ▸ ↺ Loschmidt s1 · 3 calls · 0:22 · ✓ done
  ▸ ◆ Maxwell s2 · 9 calls · 1:40 · ✓ done
Result: done
  › /status   the full status of a run
    /show     a stored plan
    /sandbox  the Docker sandbox: check, or test by hand
    /stop     stop the active run
╭─────────────────────────────────────────────────────────────────────────────╮
│ › /s                                                                        │
╰─────────────────────────────────────────────────────────────────────────────╯
  / commands · ↑ history · Ctrl-D exit   repo practice · run 20261228T1015 done
```

### 45 columns

```text
IDLE
✦ orch · Firmamentum v2

repo     practice
sandbox  docker
5h       38.1k tokens

✦ ◎ ◆ ↺ ✚

/help for commands
╭──────────────────────────────────────────╮
│ › type / for commands                    │
╰──────────────────────────────────────────╯
      repo practice · run 20261228T1015 done

RUNNING
s2: use it in the title code
  ▾ ◆ s2 · 5 calls · 0:23
      Read text.py
      Grep def slug
      Read test_text.py
      Write slug.py
      Edit slug.py
╭──────────────────────────────────────────╮
│ › type / for commands                    │
╰──────────────────────────────────────────╯
  ✦ ◆ 2/3 1:23

SCROLLED UP
     files: src/practice/text.py
  ▸ ✦ plan · 4 calls · 0:31 · ✓ done
s1: add the helper
  ▸ ◆ s1 · 14 calls · 1:12 · ✓ done
── ↓ 14 new below · Ctrl+End ───────────────
╭──────────────────────────────────────────╮
│ › type / for commands                    │
╰──────────────────────────────────────────╯
  ✦ ◆ 2/3 1:23

FOLDED
  ▸ ✦ plan · 4 calls · 0:31 · ✓ done
s1: add the helper
  ▸ ◆ s1 · 14 calls · 1:12 · ✓ done
  ▸ ↺ s1 · 3 calls · 0:22 · ✓ done
s1: done, committed 4be19c02
s2: use it in the title code
  ▸ ◆ s2 · 5 calls · 0:23 · working
╭──────────────────────────────────────────╮
│ › type / for commands                    │
╰──────────────────────────────────────────╯
  ✦ ◆ 2/3 1:23

NEEDS APPROVAL
  ▸ ◆ s2 · 9 calls · 1:40 · ✓ done
Result: awaiting_approval (s2)
s2 changed a protected file: pyproject.toml
Next: /approve s2
› /approve
Approve s2 and continue the run? This uses
plan quota. [y/N]
╭──────────────────────────────────────────╮
│ ›                                        │
╰──────────────────────────────────────────╯
  ! s2

SLASH MENU
  ▸ ↺ s1 · 3 calls · 0:22 · ✓ done
  ▸ ◆ s2 · 9 calls · 1:40 · ✓ done
Result: done
  › /status
    /show
    /sandbox
    /stop
╭──────────────────────────────────────────╮
│ › /s                                     │
╰──────────────────────────────────────────╯
      repo practice · run 20261228T1015 done
```

## 4. Keys

**New in full-screen**

| Key | Does |
| --- | --- |
| Wheel | 3 rows |
| PgUp / PgDn | One page, less 2 rows |
| Ctrl+Up / Ctrl+Down | One row |
| Ctrl+Home / Ctrl+End | Oldest line / newest line, and follow again |
| Ctrl+O | Fold or open the sections |
| Click | A section header folds it; the "new below" bar jumps down |
| Shift+drag, then Enter | Select and copy (done by the terminal) |

**Unchanged:** Enter, Tab, arrows, Right, Ctrl+J, Ctrl+R, Ctrl+G, `/`, `?`, Ctrl-D, and Up for a queued line. Ctrl+L redraws the screen.

- **Esc** closes the menu, then the cheat sheet, and only then stops a run.
- **Ctrl-C** clears typed text first, then counts 1, 2, 3 as now.

**Clashes with Windows Terminal** (I checked its defaults and your key bindings, version 1.25)
- None of the new keys are taken.
- **Ctrl+C is copy in your settings.** If nothing is selected, orch gets it, and during a run that means stop. Enter is the safer copy key.
- Ctrl+Shift with arrows, PgUp/PgDn, Home or End scrolls the terminal's own history, so orch does not use them.
- Ctrl+Shift+K clears the terminal itself. orch cannot block it; Ctrl+L redraws.

## 5. Commits

Each one is green through the hook, local, and never pushed.

| # | Commit |
| --- | --- |
| 1 | `docs(docs): add the full-screen plan` |
| 2a | `fix(adapters): keep child processes off orch's console` (docker and test children) |
| 2b | `fix(executor): keep git off orch's console and never prompt` |
| 3 | `refactor(shell): draw blocks from data, not from baked styles` |
| 4 | `fix(shell): mark private blocks as not recorded` |
| 5 | `refactor(shell): feed the input box from one state record` (also merges the two `_clip`s) |
| 6 | `feat(shell): draw a transcript pane from cached rows` (limits, speed and memory tests) |
| 7 | `feat(shell): save and restore the terminal around an app` |
| 8 | `feat(shell): run the shell loop on its own thread` |
| 9 | `feat(shell): add the full-screen app` |
| 10a | `feat(cli): choose full-screen with a flag or ui.screen` |
| 10b | `test(tests): add a full-screen demo with fake agents` (`uv run python tests/tty/demo.py`) |
| | **Stop: you try `uv run orch --fullscreen`.** Commands, runs, approvals, queue, scrolling and all exits work |
| 11 | `feat(shell): show that new output is below` |
| 12 | `feat(shell): show the cheat sheet in the full-screen pane` |
| 13 | `fix(shell): keep the old screen hidden while the editor is open` |
| 14 | `feat(events): mark the start and end of each agent call` (unique ids, result) |
| 15 | `feat(shell): keep every call of a section in the block log` |
| 16 | `feat(shell): fold and open sections with Ctrl+O` |
| | **Stop: second try** |
| 17 | `test(tests): cover full-screen at three widths` |
| 18 | `docs(docs): describe full-screen mode` |
| 19 | `feat(config): make full-screen the default` (**only after you approve the switch**) |

Commits 3, 4, 14 and 15 will probably change existing tests. What inline prints, every golden and every transcript assertion stay the same.

## 6. Test plan

**Fast tests**
- Scrolling, following, folding, limits, and keeping your place on resize.
- A line typed before a question never answers it.
- Lock test, with the no-lock version as a control that must fail.
- **2,000 blocks:** a key press redraws no old block. The timing test allows a 50 ms median, looser than the target so a busy PC does not fail it.
- **Memory:** log plus cache stay under 50 MB at the limits.
- The 6 states at 3 widths as goldens, plus ASCII and `NO_COLOR`.
- Queue, `/approve`, `-c`, Ctrl+R and the menu run against both modes.

**Real-terminal tests**
- **Restore:** the trial's before-and-after check of text, cursor, modes and title. It covers `/exit`, Ctrl-D, an error in a key, a draw and the loop, the third Ctrl-C (also with a stuck loop and live children), and Ctrl+Break.
- `/clear` never sends the "erase history" code, and the transcript file keeps its lines.
- Wheel, resize just after start, and output while scrolled up.
- The test emulator (`pyte`) does not know the alternate screen, so the harness needs a small addition.

**Hook time.** The 41 terminal tests take about 168 s in total, and the hook stops at 720 s. I will add at most 25.

**You check by hand:** Shift+drag and copy (also while output streams), right-click, no blinking, font zoom, the bell, and the classic PowerShell window.

## 7. Risks, and what I leave out

| Risk | What I do about it |
| --- | --- |
| A thread reads data it does not own | State record only; a test fails if screen code touches `Session` |
| Ctrl+C with nothing selected stops a run | The hint says Enter; one press only stops the run, and `/resume` continues it |
| A selection is lost while output streams | Scroll up first; the view then stands still |
| orch is killed by Task Manager | It cannot clean up; the README gets a one-line fix |
| Stray prints break the screen | They become dim lines in the pane, not recorded |
| Windows Terminal leaves old text behind | Ctrl+L, and a full redraw after each resize |
| Commit 2 changes how all children start | Own commit with title and kill tests |

**Left out of 6e**
- Your list: 6d features, search in the transcript, idle animations.
- orch's own drag selection (option C).
- Choosing one section by keyboard.
- Switching mode without a restart.
- Mouse clicks inside the input box.

## 8. Questions, all answered with the default

1. Should Ctrl+O act on all sections, with a click for just one? **Default: yes.**
2. Should sections fold by themselves when they end well? **Default: yes; failed ones stay open.**
3. Is Shift+drag fine for selecting? **Default: yes.**
4. Should Enter jump to the newest line? **Default: yes.**
5. May the slash menu open above the box in full-screen? **Default: yes; inline keeps it below.**
6. May commit 2 also cover one-shot commands? What they print stays the same. **Default: yes.**
7. Is 5 s of clean-up after the third Ctrl-C fine? **Default: yes; the terminal is already back by then.**
8. Should inline also restore the old tab title? Today it leaves it empty. **Default: no, inline stays as it is.**

Sources: [Windows Terminal selection](https://learn.microsoft.com/en-us/windows/terminal/selection), [its default keys](https://raw.githubusercontent.com/microsoft/terminal/main/src/cascadia/TerminalSettingsModel/defaults.json), [wheel on the alternate screen](https://github.com/microsoft/terminal/issues/3321), [Claude Code full-screen](https://code.claude.com/docs/en/fullscreen)
