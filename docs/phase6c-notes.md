# Phase 6c notes: live demon activity

22 Dec 2026 · branch `v2`. Built with fakes and recorded stream samples. **6c is done except the final real check.**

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

## What has and has not been checked against the real CLIs

- Checked: after the adapters moved to `stream-json`, one `orch ask` to each of `claude` and `agy` answered and recorded its tokens.
- Not checked: tool-call events during a real run, and the live display in a real terminal. That is the final real check.

## Left for later

- **6d:** planning activity in one-shot `orch run`; planning holds the run lock.
- **6e:** folding a demon's lines (Ctrl+O). The lines are already tagged with their run and call.
- **Seen while testing, older than 6c, not fixed:**
  - A box that was open while a job ran keeps redrawing (about 7 times a second) until your next input, because prompt_toolkit starts its refresh loop once per box.
  - Below about 60 columns the `[y/N]` cost question shows as `Window too small...`.

## Hand checks

Worth a look in Windows Terminal during the real check, because no test can see them:

- Does the box flicker while lines scroll above it?
- Does the crest read well on your colour scheme?
- Is the bell audible when a run stops for you?
