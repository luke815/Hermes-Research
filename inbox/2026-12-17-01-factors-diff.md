---
id: 2026-12-17-01-factors-diff
mode: run
created: 2026-12-17T16:00Z
expires: 2026-12-31T16:00Z
title: What the box changed in factors.py and two tests and never committed
---
Read only. recover.py has listed uncommitted edits to code on the box and leaves them alone. This posts which code files
differ from the last commit and the whole difference for the three files in question, so it can be judged on GitHub and
either merged as a pull request or dropped.

```run
# which code files differ from the box's last commit, and which are not committed at all
git status --short --branch --untracked-files=normal -- regime_tester scripts tests ops/cron
# the commit they are compared with
git log -1 --format='%H %cI %an: %s'
# how much changed, then all of it (staged or not)
git diff --stat HEAD -- regime_tester/factors.py tests/test_confirm_cross_section.py tests/test_regime_tester.py
git diff HEAD -- regime_tester/factors.py tests/test_confirm_cross_section.py tests/test_regime_tester.py
```
