# regime-alerts (Hermes no-agent cron job: no model, no tokens; every 15 minutes)

Added 2026-12-17. The owner decided that what must run nonstop is a plain script on the box, with no model in the
loop, and asked for intraday Telegram alerts when the risk state changes or an open long/short position moves more
than a set amount during the day. This job posts nothing unless something crossed a threshold. Since the paper desk
it also posts that book's trades, its way to the brake and the LS2 study's results; it places no order.

Install (once, from /opt/data/workspace/regime-tester; check `hermes cron create --help` lists --no-agent and
--script first, and stop and post the help text if it does not):

    sh scripts/install_cron_scripts.sh
    hermes cron create "*/15 * * * *" --no-agent --script regime_alerts.sh --name regime-alerts-script --deliver <the delivery target the regime-hourly-script job uses, from hermes cron list>
    hermes cron run <the new job's id>        # once: usually nothing; a first run can post the positions already 10% or more from entry

What it does: ops/cron/scripts/regime_alerts.sh runs `sh scripts/py scripts/intraday_alerts.py` and prints its POST
lines without the word POST, and nothing when there are none. Hermes posts the stdout as it is and posts nothing for an
empty one. A run without the script's END line prints "regime_alerts crashed: <last line>" ("no output, exit <code>"
when it printed nothing), the same line at most once every six hours (ops/alerts_last_crash, box-local; while ops/
cannot be written, /tmp/regime_alerts_last_crash; while neither can, only the first run after 00, 06, 12 and 18 UTC
posts it). It always exits 0.

The lines, with the defaults of ops/alerts.json (ops/RUNBOOK.md, "Intraday alerts", says how to change them):

    ALERT long PIEVERSE +12.4% since entry 2026-12-15
    ALERT long PIEVERSE +2.1% since entry 2026-12-15 (last posted +12.4%)
    ALERT short EVAA -11.0% since entry 2026-12-15 (price +11.0%)
    ALERT basket spread -5.2% since entry 2026-12-15 (long leg -3.1%, short leg -2.1%; last posted +0.4%)
    ALERT long X +12.0% since entry 2026-12-15 (listed 2026-12-17, after the entry close)
    ALERT short ZRO -12.9% since entry 2026-12-22 (price +12.9%; 1.25% of the paper book, costs 0.16%)
    ALERT long STRK -10.4% since entry 2026-12-22 (not in the paper book)
    DESK paper trades for tonight's close (Tue 22 Dec, 24:00 UTC), by a rule that failed its history test: buy AAA, BBB 1.25% each; sell short CCC, DDD 1.25% each; BTC hedge short 0.41%. Percent of the paper book.
    DESK paper book 5.1% below its peak at live prices (brake at 10%, decided at the daily close)
    DESK paper book stopped on Sat 9 Jan: the book was 11.2% below its peak. Everything leaves at the Sun 10 Jan close. Only the owner can restart it.
    DESK paper book entered the list of Mon 21 Dec at the Tue 22 Dec close, by a rule that failed its history test: 6 long, 6 short, BTC hedge short 0.41% of the paper book. Its trades were not posted before that close; all of them are on the Desk tab
    DESK no targets yet, 6 hours to the close: without a list by 24:00 UTC the paper book holds nothing this week. Why: <what the desk waits for>
    DESK no paper list was entered at the Tue 22 Dec close: the paper book holds nothing this week, and the next list is entered at the Tue 29 Dec close at the earliest
    LS2 gates passed: all 4, over 310 weeks. The study is scored once, on a later night
    LS2 gates failed: <gate> (<why>). Nothing is scored, and the paper desk keeps its rule
    LS2 verdict: <book> NOT PROVEN, <mean>% a week, t <t>; <book> FAIL, ... Scored once, on <day>, over 310 weeks; ...
    ALERT risk state risk_off_trend_down -> neutral (dial 0.14 -> 0.70), card 2026-12-18
    ALERT risk dial 0.14 -> 0.20 (state risk_off_trend_down), card 2026-12-18
    WATCH BTC 91,240 above its 200-day level 90,880: btc_vs_200d below -> above if it closes there on 2026-12-17; risk state would be neutral (now risk_off_trend_down); provisional, decided at the close
    WATCH BTC 90,610 back below its 200-day level 90,880: no btc_vs_200d flip if it closes there on 2026-12-17; risk state stays risk_off_trend_down; provisional, decided at the close
    STALE live marks 47 min old (data/intraday/marks.json, 2026-12-17T09:13:00Z): no position or BTC alerts until they are fresh
    NOTE week 2026-12-14 not watched: short JCT (no live mark)
    +3 more: long STRK +10%, short ZRO -10%, basket -5%

A position posts each time its P&L is 10 points from the P&L last posted, either way, so a fall from a posted high
posts too. The basket's two legs carry the P&L sign and add up to the spread. A WATCH line posts at each change of
side, at most 6 per input a day. The DESK and LS2 lines post once for their event. With "desk_lines": false in
ops/alerts.json, without dashboard/keys/desk.json or with one over 2 days old, the ALERT lines are as they were before
the desk and there is no DESK line. The state file of an earlier version is read on: nothing is posted again.

What it reads, all files on the box, no vendor call: data/intraday/marks.json (every USDT perpetual's Binance mark,
written by the live daemon at each 5-minute pull since 2026-12-17; until the live daemon is restarted onto that code
the top-100 store data/intraday/5m/ stands in), results/ls_ledger.csv (the open week's list; LATE rows are not
positions), data/panel_xs (the entry closes of the book's names, once a week, and BTC's last close for the hedge),
dashboard/keys/risk.json, dashboard/keys/desk.json and what is beside it (ops/desk.json, ops/desk_refused.json,
results/desk_targets/), the LS2 records in results/ and, once a day, data/panel.csv. State: ops/alerts_state.json
(box-local, gitignored): the open week with its entries and the P&L last posted, the pending list, the risk card last
posted, today's BTC levels, when each notice last went out, and under desk and ls2 what was said of them; desk.key says
whether the desk's key is used and why not.
To see what is watched: `python3 -m json.tool ops/alerts_state.json`, or `sh scripts/py scripts/intraday_alerts.py
--dry-run`, which prints what a run would post and saves nothing.
