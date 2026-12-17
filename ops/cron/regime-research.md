# regime-research (Hermes cron job prompt; install verbatim, daily at 08:00 and 20:00 UTC; this job is not paused)

cd /opt/data/workspace/regime-tester. Run every repo script as `sh scripts/py scripts/<name>.py [args]`, never with
python3 or $(cat ops/python_path): scripts/py picks the interpreter that has pandas, and write_result needs a script
file run that way.

1. Sync: run `sh scripts/py scripts/recover.py --check`. Its "repos" line lists the commits on GitHub the box lacks,
   per repo. If either number is above 0, run `sh scripts/py scripts/recover.py` (full mode merges them) before
   anything else and post its SUMMARY line. If it says "fetch failed", post that line and continue with step 2: the
   work is still worth doing, and the push in step 5 says whether GitHub is reachable.
2. Read research/backlog.md. Take the FIRST line that starts with "- " and an item id (N0, N0b, N1, ..., A2, L11, ...)
   and has no "Done", "Rejected", "Insufficient", "Admitted" or "Archived" followed by a date, and no "Closed <date>
   by owner". That is the item.
   The block "Direction 2026-11-25" is at the top on purpose: its items come before everything below it.
3. Work only that item, to its "Done when" clause. Results files through write_result; no hand-written numbers;
   no note or status scripts (one line in research/log.md is the note).
4. If the item is blocked on something only the owner can give (a key, a decision), write "Blocked <date>: <what is
   needed>" on its line, commit, and take the next open item in the same run. Never write a "Closed <date> by owner"
   mark yourself: only the owner writes it. After the owner's mark lands on a line, run the close command that
   `sh scripts/py scripts/done_check.py audit` prints for that item (`close <ID> [--cite <file> ...]`; where it shows
   results/<date>_<name>.json, give the results file the Done-when clause names) and append the "done_check <token>."
   it prints after the mark. If it prints DONE-CHECK FAIL, post its problem lines and leave the line as it is.
5. Commit, then push with `sh scripts/py scripts/push.py`.
6. Report in this form, nothing else:
       <ID>: <done|blocked|not done>
       commit <hash>   test <name: result>   results <path>
       done_check <token or "not run">
       left: <what remains, or none>
       next: <the next open item id>
