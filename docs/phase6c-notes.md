# Phase 6c notes: live demon activity

24 Dec 2026 · branch `v2`. Built with fakes and recorded stream samples, then checked once against the real `claude`. **6c is done.**

## What you see

- Each tool call a demon makes gets a line above the input box: `◆ Maxwell ▸ Edit src/practice/text.py`. Below 60 columns the name is dropped and a path is cut to its file name.
- The status row shows the demon's verb (charting, surveying, forging, weighing, mending) with a gliding crest and, from 100 columns, the newest call. While `orch` runs a step's tests it says `testing s2`; `/ask`, `/merge` and `/sandbox test` name no demon.
- More than 20 calls in 2 seconds are summed up as `+N more`. The status row still follows every call.
- One-shot `exec`, `run`, `resume` and `approve` on a terminal print the same lines and row (`Ctrl-C stop` instead of `Esc stop`). `--plain`, non-terminal output and the planning part of `orch run` are unchanged.
- `ui.reduced_motion: true` holds the marker and the verb still.

Only tool calls are shown. The agents' words, tool results and plan text never reach the screen through these lines, and activity is never written to the shell transcript.

## Raw stream files

Every agent call that belongs to a run saves what its CLI printed, as it arrives.

| Question | Answer |
| --- | --- |
| Where | In the target repo, `.orch/runs/<run id>/`: `scout_stream_N.jsonl` and `planner_stream_N.jsonl` at the top, `builder_stream_N.jsonl`, `reviewer_stream_N.jsonl` and `repair_stream_N.jsonl` under `steps/<step>/`. A fallback to a second model saves its own file (`_hop1`). |
| What is in them | The CLI's standard output, one JSON object a line: the agent's words, each tool call with its inputs, tool results (**file contents and command output**), the final result and the token counts. Nothing is redacted. |
| How long they are kept | Until you run `orch clean <run>` (or `/clean`). Nothing expires on its own. `clean` also removes them for a run that was only planned. |
| `/ask` and `orch ask` | Save none. |

**Add `.orch/` to the `.gitignore` of every target repo.** `orch` ignores the folder in its own clean-tree check, but it does not stop you, or another tool, from committing it.

**Known gap:** `orch clean` leaves the streams of a run that a process holds, but planning takes no run lock. Cleaning a run while it is still planning can delete the stream of a finished scout call. A file that is being written cannot be deleted on Windows. Listed for 6d: planning should hold the run lock.

## Processes

Each agent CLI is started suspended, put in a Windows Job Object and then resumed, so its whole process tree ends with the call. `taskkill` is still used beside the job. If the child cannot be put in the job, the call fails before any prompt is sent.

Each one also gets a hidden console of its own. `claude -p` sets the title of the console it runs in, and in a shared console that was the terminal tab's title. (`claude --version` does not do it, so it is no use for testing this.)

## Printing above the box

A line printed while the box is open goes through `above_box` (`console.py`): erase the box, write, draw the box again, wrapped in synchronized output (`ESC[?2026h` to `ESC[?2026l`) so that the terminal shows one update. Do not use prompt_toolkit's `print_formatted_text` or `run_in_terminal` for this: they add an erase and redraw of their own, outside the update. Windows Terminal has the mode in stable versions since 1.23.20211.0; other terminals ignore the marks.

## What has and has not been checked against the real CLIs

- Checked: after the adapters moved to `stream-json`, one `orch ask` to each of `claude` and `agy` answered and recorded its tokens.
- Checked on 24 Dec 2026 with one real run in the shell (Sonnet for every role, sandbox on), which stopped once for approval and finished:
  - 87,278 tokens: planner 16,234, builder 45,360, reviewer 25,684;
  - 9 tool calls on the screen, the same 9 as in the raw streams;
  - one bell, at the approval stop;
  - no agent text or tool output in the transcript, no cooldown, no process left over.
- The run showed two faults, both fixed after it: the tab title said `claude` during calls, and the box blinked when lines printed above it. The fixes are tested with fakes; no real run has been made since.
- Not checked: tool calls of a real `agy` run.

## Left for later

- **6e (next, before 6d):** full-screen mode, and folding a demon's lines (Ctrl+O). The lines are already tagged with their run and call.
- **6d:** planning activity in one-shot `orch run`; planning holds the run lock.
- **Open:** just after `/approve` the status row says `Maxwell` for up to a second before `testing s1`.
- **Seen while testing, older than 6c, fixed on 22 Dec 2026:** the box kept redrawing after a job ended, and the `[y/N]` cost question could not be read in a narrow window.
