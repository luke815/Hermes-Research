# The inbox: instructions from GitHub to the box

A file here is an instruction to the box. Claude opens a pull request that adds `inbox/<id>.md`. The owner's merge is the
approval. Within a few minutes the box does it, puts the answer in `outbox/<id>.md` on main and posts one line to
Telegram. Nobody copies messages. Set up and cron jobs: `ops/cron/regime-inbox.md`. When something is off:
"The GitHub inbox" in `ops/RUNBOOK.md`.

## Write an item

One file directly in `inbox/`, named after its id: `<date>-<nn>-<words>.md`, lower case letters, digits and hyphens, at
most 80 characters (`2026-12-17-01-factors-diff.md`). An id is used once. It starts with a header:

    ---
    id: 2026-12-17-01-factors-diff      the file name without .md
    mode: run                           run or ask
    created: 2026-12-17T16:00Z          UTC, not in the future
    expires: 2026-12-31T16:00Z          UTC, at most 30 days after created; not started after this
    title: What the box changed         one line, at most 120 characters
    ---

All five lines, no others. A working example is `examples/2026-12-17-99-example.md`. Files in `examples/` and this
README are never picked up.

**mode: run** is a list of command lines that a script runs. No model, no credit. The lines are the ones in the file's one
block that starts with ```` ```run ````, at most 20; empty lines and lines starting with `#` are skipped, and text outside
the block is for the reader. They run in order, and one that fails does not stop the next. What may run:

| Line | Limits |
|---|---|
| `sh scripts/py scripts/<name>.py [args]` | the script is committed and the box's copy is exactly that; 60 minutes |
| `git status`, `log`, `diff`, `show` | options from the list in `scripts/inbox_commands.py`, none before the subcommand; 2 minutes |
| `cat`, `head`, `tail`, `grep`, `wc`, `ls` | files inside the repository; 2 minutes |
| `hermes --version`, `hermes cron list [--all]`, `hermes plugins list` | as written; 2 minutes |

There is no shell: no pipe, redirect, `;`, `&&`, `$VAR`, `$(...)` or `*.txt`. A path that leaves the repository, or names
`.git`, `.env`, another hidden file or something that looks like a key file, is refused. So is a URL. `procmgr.py` runs
only as `status`, `supervise`, `start <name>` and `restart <name>`. A refused line is reported with the reason and the
other lines still run.

A merged pull request with code in it is on GitHub, not yet in the box's checkout. If a line needs that code, put
`sh scripts/py scripts/recover.py` before it.

**mode: ask** is a question or a task for Hermes, the model: everything under the header is its prompt. It costs credit. It
gets one at a time and has two hours. It is the way for anything that needs judgement or is not on the list above.

## Read the answer

`outbox/<id>.md` starts with a header. `status` is one of:

| Status | Meaning |
|---|---|
| `running` | taken, and started as soon as this file is here; the answer replaces it |
| `done`, `partly`, `failed` | mode run: every line worked, some did, none did. The `commands` line has the counts |
| `answered` | mode ask: the model's answer |
| `refused` | not started, with the reason |
| `expired` | not started: `expires` had passed |
| `interrupted` | it was cut off: the box restarted, the process was killed, or the model wrote nothing in two hours. The file says how far it got |

Nothing is ever run twice, and nothing that was refused, expired or interrupted is tried again. To repeat or correct an
item, open a new one with a new id. Do not edit, move or put back a file that was merged. An item changed before the box
took it is refused. Once it was taken (it has a file in `outbox/`, refused ones included), a change to its file or a second
file under its id is ignored, and the outbox file stays as it is: it answers the first version. The box posts one
Telegram line about such a change and nothing on GitHub.

Of a long output the first 120,000 and the last 60,000 bytes are kept, and the gap is marked. Keys show as `***`.

## How to merge

On GitHub, with "Create a merge commit". After a squash or rebase merge the item is refused: git cannot tell those from a
file pushed straight to main, and the box pushes to main itself. For the same reason an item must not come with a push
from anywhere else, such as one push that lands several branches at once: put those branches into one pull request and
merge that. A refused id is used up.

The merge approves every file under `inbox/` that the pull request holds at that moment, whoever put it there. The box
can push to branches too, so look at the "Files changed" tab before merging, also for a pull request about something else.
