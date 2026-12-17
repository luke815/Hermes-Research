# The outbox: the box's answers

`<id>.md` is the answer to `inbox/<id>.md`, written by scripts on the box (`scripts/inbox_run.py` for mode run,
`scripts/outbox_write.py` for mode ask). What the header says is explained in `inbox/README.md`. Do not add or edit files
here by hand: an id that has a file here counts as taken and is not run, and the box posts one line saying so. GitHub's
copy is the real one. One written by hand on the box is put back before main is merged, and what it said is kept in
`ops/inbox_state/strays/`.
