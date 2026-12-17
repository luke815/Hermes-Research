# regime-inbox and regime-inbox-ask (the GitHub inbox; every 3 and every 5 minutes)

Added 2026-12-17. Until then the owner copied every message between Claude and Hermes by hand. Now a merged pull request
that adds `inbox/<id>.md` is the instruction and `outbox/<id>.md` on main is the answer (`inbox/README.md` has the format).
Two jobs:

- **regime-inbox**: no agent, no model, no tokens. Finds what was merged, runs the mode run items, reports everything.
- **regime-inbox-ask**: a model job with a gate script. The gate prints one mode ask item as the prompt, or
  `{"wakeAgent": false}`, which skips the run with no tokens. Only a question costs credit.

## Install (once, from /opt/data/workspace/regime-tester, after the pull request is merged)

    sh scripts/py scripts/recover.py
    sh scripts/install_cron_scripts.sh
    hermes cron create "*/3 * * * *" --no-agent --script regime_inbox.sh --name regime-inbox --deliver <the delivery target the regime-hourly-script job uses, from hermes cron list>
    hermes cron create "2-59/5 * * * *" "Do the one inbox item in the script output, following its How to answer steps exactly. End with exactly [SILENT]." --script regime_inbox_ask.sh --name regime-inbox-ask --deliver local
    hermes cron run <the regime-inbox job's id>

- The pull request has to be merged on GitHub with "Create a merge commit", not pushed to main: the first item in it is
  refused otherwise.
- recover.py first: it brings this code into the box's checkout and restarts the scheduler, which has to know the inbox's
  lock.
- `--deliver local` on regime-inbox-ask is meant: the model posts nothing. regime-inbox posts the start and the end of a
  question as it does for a run.
- The last command posts `inbox 2026-12-17-01-factors-diff: done, 4 ok, 0 failed, 0 refused; answer in
  outbox/2026-12-17-01-factors-diff.md` when that item has not been taken yet. After that a pass with nothing to do
  posts nothing.

To stop it: `hermes cron pause <id>` for either job. An item that is running goes on to its end; its answer is pushed by the
job itself and its line posted by the next pass.

## What it posts

| Line | When |
|---|---|
| `inbox <id>: started, 2 command(s); a line follows when it ends` | a job still running 40 seconds after its start |
| `inbox <id>: done, 2 ok, 0 failed, 0 refused; answer in outbox/<id>.md` | the end (`partly`, `failed`, `answered` likewise) |
| `inbox <id>: refused: <why>; answer in outbox/<id>.md` | not started |
| `inbox <id>: expired: ...`, `inbox <id>: interrupted ...` | not started in time; cut off and not repeated |
| `inbox <id>: its file was changed after the item was taken; the change is ignored ...` | an id used again, once per change |
| `inbox <id>: not run: outbox/<id>.md was on GitHub before this box took the item ...` | a file put there by hand, once |
| `inbox <id>: not started yet, its claim cannot be put on GitHub (<why>) ...` | after half an hour, once |
| `inbox <id>: a question is waiting and the job regime-inbox-ask has not taken it` | after half an hour, once |
| `inbox: GitHub does not answer since <n> minutes ...` | after half an hour, then every six hours |
| `regime_inbox failed: <why>` | a pass that broke, or one item that could not be judged (it is named, and tried again); the same line once in six hours |

## How long a job may run

Read in the source of Hermes v1.0.6, the version on the box (cron/scheduler_script.py, cron/scheduler.py):
- A cron script may run 3600 seconds by default. `HERMES_CRON_SCRIPT_TIMEOUT` or `cron.script_timeout_seconds` in
  config.yaml change that. Older versions and some copies of the docs say 120.
- At the timeout Hermes kills the script and all its descendants, also those in a session of their own. `setsid` or
  `nohup` does not save a job.
- `.sh` runs under bash, a non-zero exit posts an alert, an empty stdout posts nothing.

- A model job's whole prompt is searched for injection phrases, and a hit stops the run. A question that quotes one
  ends as interrupted after two hours; so does one asked while the model's credit is out.

So a pass does not depend on that limit: it ends within about a minute (a few when GitHub hangs: each network step has 40
seconds), and one cut off is made good by the next. A job runs in a process that has been handed to
PID 1 and is no descendant of the script any more. Its own limits are 60 minutes for a script and 2 minutes for any other
command. Not confirmed, because it can only be seen on the box: which timeout the box's config.yaml sets, and that nothing
else on the Machine ends processes whose parent is PID 1. The daemons procmgr starts live the same way.
