# Pre-registration: the alt long/short board, 2026-11-26

Written before scripts/alt_ls_board.py was run on any data. The owner's question is "which alts are the best longs and
shorts to take". The honest product is a fixed ranking rule, its full-history record and a live weekly ledger, shown
together, so the board is judged by what it did and not by what it claims.

## Rule (fixed)
Universe: every name in data/panel_xs with a year of closes, listed today, crypto only (no tokenized stocks, ETFs,
indices or commodities), open interest at or above $20M and 24-hour volume at or above $15M from data/universe.csv.
BTC and ETH are benchmarks, not members.
Signal at the Monday close: rs30 = the name's 30-day return minus BTC's 30-day return. Crowding: the funding rate's
trailing-365-day percentile.
Longs: the top decile by rs30 whose funding percentile is below 0.8. Shorts: the bottom decile by rs30 whose funding
percentile is above 0.2. Equal weight, entered at the close after the Monday close (lag 1), held 7 days. Costs 30 bps
round trip per name, funding carry charged by side over the hold.
Reported beside it, not traded: the unfiltered decile spread, rs7 (the 7-day relative return) and the 30-day open
interest change for each name.

## Hypothesis
Cross-sectional 30-day relative momentum among liquid alts carries forward over the next week (the long basket beats
BTC, the short basket lags BTC), and the funding filter removes the most crowded names on each side without removing
the effect. The literature supports 1-3 month cross-sectional momentum in crypto; Hermes's own A7(1) rejected 1-3 day
reversal and G24 (12-day rate of change) failed out of sample, so the 30-day horizon is a hypothesis, not a result.

## What is measured
History: for every Monday with a year of data behind it, the long basket, the short basket and the spread, net of
costs and carry, in weekly non-overlapping rows; mean, hit rate and t per period (train to 2024-06-30, validation
2024-07-01 to 2025-12-31, test 2026). The board carries the agreement of the spread's sign across the three periods.
Ledger: from the first week the script runs, each week's lists and their realized 7-day relative returns, filled when
the hold ends; cumulative hit rate and mean by side.

## Pass rule for calling it more than a ranking
The weekly spread has the same sign in all three periods with validation |t| >= 2.5 and at least 40 weeks in
train + validation, and the 2026 hit rate is above 0.5 over at least 20 weeks of the live ledger. Until then the board
is a ranking with its record attached. The rule is not tuned: no threshold, horizon or filter is changed on the basis
of the history; a change is a new pre-registration with a new ledger.

## Refutations to run if it passes
Lag 2; decile = top/bottom 20 percent; hold 14 days; drop the best 3 weeks; a universe without the funding filter;
the same rule on 2021-2022 only; and whether the spread is explained by beta (regress basket relative returns on BTC's
return over the hold).

## Amendment 2026-12-17: the funding reading must be fresh (owner decision)
The 2026-12-17 audit found fund_pct the same for every name on the 2026-12-07, 2026-12-14 and 2026-12-16 lists, and
fund_bps_day null on every row of the 2026-12-16 board: the percentile ranked the last funding value on file however
old it was. The code says why: no committed writer extended the funding column of data/panel_xs after the A1 rewrite
of 2026-11-20 (scripts/panel_xs_funding.py now does; scripts/probe_panel_xs_funding.py reads where each file's funding
ends). On the 2026-12-16 board that frozen reading removed ICNT, IDOL and VVV from the longs and BULLA and AKE from the
shorts.
From the next week's basket on (Mondays after 2026-12-17), the crowding percentile reads a funding reading only when
it is dated at most 3 days before the list's date (FUND_MAX_AGE_DAYS in scripts/alt_ls_board.py). A name without one
has no percentile and is not filtered, as a name with no funding never was, and its board row says why (fund_note).
This is a data rule, not a tune: it was not chosen on the history or the ledger, and no threshold, horizon, decile or
cost changes. Past weeks stay as they were: weeks already in results/ls_ledger.csv keep their lists, rows listed under
the cut carry fund_rule max_age_3d and the ledger scores the two apart, and the history reads the old reading on
Mondays up to 2026-12-17, from the funding that was on file that day: the cells scripts/panel_xs_funding.py fills
later are left out of those weeks' baskets and, for weeks that had ended by then, of their carry.
history.cut_every_week gives the same weeks with the cut on every Monday and names the weeks whose baskets it changes.
Whether the weeks listed before the cut count toward the pass rule's 20 live weeks is the owner's call; the ledger
keeps them apart either way.
