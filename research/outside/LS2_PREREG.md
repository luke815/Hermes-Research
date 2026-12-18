# LS2 and the paper desk: pre-registration

Commit this file unchanged as `research/outside/LS2_PREREG.md` before any LS2 code runs on real data. Nothing in it was chosen from LS2 results, because none exist. Simulation figures come from synthetic prices.

**In short**
- LS2 asks one question: do coins that are expensive to hold, wild and newly listed do worse over the next week than coins that are not?
- Two books are tested once on about 300 weeks: three signals averaged, and funding alone.
- Passing needs a t of 3.6 after costs. The likeliest result is "Fail" or "Not proven".
- The desk is a paper book. It places no orders and sizes in percent of a notional book.

---

# Part 1. The study

## 1. What is already known
- Nothing cross-sectional has passed a held-out test in this repo. About 130 cells have been tried, give or take 20.
- **Funding is a re-test.** `xs_funding` (2026-11-16) ranked coins on 7-day funding without crediting the funding itself. High funding went with lower returns in the first two periods and higher returns in 2026. No held-out t reached 2. So the funding book may well fail condition 3 below.
- Papers disagree on the sign for volatility. Listing age rests on industry reports about spot listings.
- The 2026 data is not unseen: the signals were chosen knowing the repo's failures. Only weeks after this commit are clean.

## 2. Data
- **History:** `data/panel_xs_long`, built by `scripts/panel_xs_long.py` from Binance's public archive, and from its API for days the archive lacks: daily bars and funding settlements of every USDT perpetual ever listed, live or settled, one file per contract life. It is cut at 2026-11-30.
- **After that:** `data/panel_xs/binance_*.csv`. Bybit and OKX files are refused.
- **Funding:** a fraction per day, the sum of that day's settlements.
- **Not used:** open interest, long/short ratio, basis, market cap.
- **Weeks:** every Monday from 2021-01-04 with at least 40 eligible names, through signal Monday 2026-12-07 (exit close 2026-12-15). Other Mondays are skipped and listed. The book is closed for a skipped week.
- **Periods:** early to 2024-06-30, middle 2024-07-01 to 2025-12-31, 2026. "Recent" means from 2024-07-01.

## 3. Timing
- `t` is a Monday bar, which closes at 24:00 UTC. Signals use data through `t`.
- Entry is the Tuesday close `e = t+1`. Exit is the next Tuesday close `x = t+8`.

## 4. Eligible names at `t`
A day is **traded** when `volume_usd > 0` and, where high and low exist, `high > low`.

1. Crypto coin: Binance's `underlyingType` is COIN, the name is not in `universe_rank.NOT_CRYPTO`, and it is not in the exclusion list in `research/outside/ls2_classes.json` (BTC, ETH, stablecoins, index contracts, metals). A contract with no type on file counts as a coin and is listed.
2. At least 120 days since its first traded day. The listing is the contract life: a settlement and relisting, seven or more days without trading, or a change of price unit starts a new one (`regime_tester/panel_long.py`).
3. Traded on `t`, on each of the last 7 days and on at least 28 of the last 30.
4. 30-day median `volume_usd` of at least $15M (the current board's floor).
5. At least 80 of the last 90 daily returns present.
6. At least 6 of the last 7 daily funding sums present.

Rules 1 to 5 make a name **tradeable**. Rule 6 as well makes it **eligible**. A name without funding is excluded and counted, never treated as zero.

## 5. Risk estimates (90 days through `t`)
Daily returns are clipped to ±30% here only, never in the profit and loss.
- **`ALT`:** each day, the mean of (coin return minus BTC return) over the names tradeable on the last Monday before that day. Days before the first such Monday use that first list.
- **`beta`:** slope on BTC alone, then 2/3 of it plus 1/3 of the median across tradeable names.
- **`gamma`:** slope on `ALT` in a regression on a constant, BTC and `ALT`.
- **`s`:** standard deviation of that regression's residual.

## 6. Signals
Higher means long. Signs are fixed.

| Signal | Formula | Reason |
|---|---|---|
| FUNDING | minus the mean daily funding over days `t-6..t` that are present | Crowded longs pay to stay in |
| CALM | `-s` | Buyers overpay for lottery-like coins |
| AGE | natural log of days since the first traded day of the current listing | New coins carry unlock and insider supply |

## 7. Scores
1. Each signal becomes `u = (rank - 0.5)/n - 0.5` across eligible names, with average ranks for ties.
2. Three-signal book: the mean of the three `u`. Funding book: FUNDING's `u` alone.
3. Regress the result across names on a constant, `beta` and `gamma`, each clipped at its 2.5th and 97.5th percentile. The residual is the score.

## 8. Portfolio
- **Names:** `k = round(0.2 n)` a side.
- **Hold band:** a held name that is still eligible stays while its rank from its side's end is at most `floor(1.5 k)`. If more than `k` qualify, the best ranked stay. Free places go to the best-ranked names not held. Equal scores are ordered by symbol.
- **Weights:** proportional to `1/s`, with `s` clipped to the 10th and 90th percentiles of tradeable names. No name exceeds `min(1.5/k, 12.5%)` of a full side. Excess is spread pro rata over uncapped names. If every name is capped, the rest stays uninvested.
- **Sides:** the larger side is scaled down to match the smaller.
- **BTC hedge:** `h = -sum(w * beta)`, reset weekly.
- **Units:** percent of one full side.

## 9. Costs and funding
- **Trading:** 15 bps each way at $100M or more of 30-day median volume, 30 bps below, 6 bps for BTC. Charged on the change from last week's drifted weight, and on the final exit.
- **Reach:** these are the tiers in `regime_tester/costs.py`. The $100M line is where a square-root cost law gives about the same cost for $1M a side. **The verdict holds for books up to about $1M a side.**
- **Funding for `i`:** `sum over d = e+1..x of f(d) * close(d-1) / close(e)`. Longs pay it and shorts receive it.
- **Missing funding day:** charged against the position at that day's median absolute funding across tradeable names.
- **Settled contract:** after three days in a row without trading, the name leaves at its last traded close and pays 5% of its weight, whichever side it is on.

`net = sum(w * price return) + h * BTC return - funding - trading - settlement charges`

## 10. Verdicts
Each book gets its own verdict.

**PASS** needs all five:
1. Net t of at least 3.6 over all weeks (Newey-West, 4 lags).
2. Net t of at least 2.0 over recent weeks.
3. Mean net return above 0 in 2026.
4. Mean still above 0 without the best 3 weeks and, separately, without the best coin.
5. After regressing weekly net return on BTC's weekly return and the weekly mean of tradeable names minus BTC, the alpha has t of at least 2.0.

**FAIL:** mean net return at or below 0, over all weeks or over recent weeks.

**NOT PROVEN:** anything else.

**NO VERDICT:** a gate failed.

**Why 3.6.** About 130 earlier cells plus LS2's four (two books, CALM alone, AGE alone), rounded up to 150 for uncertainty. A 5% two-sided Bonferroni test needs z = 3.59. The next cross-sectional study starts its count at 150.

## 11. What is reported
For both books, over all weeks, each period and each year:
- Mean, 95% interval, t, standard deviation, Sharpe, worst and best week, largest drawdown. The interval is a circular block bootstrap: 6-week blocks, 10,000 draws, seed 20261217.
- The split into longs, shorts, BTC, funding and costs. Each side is split into "alts as a group" and "picking".
- Alpha, beta to BTC and beta to alts, plus the mean result in the best and worst fifth of alt weeks.
- Weekly turnover, the result with costs doubled, and the share of profit from the top five coins and weeks.
- Mean return by score quintile.
- Capacity at $0.25M, $1M, $5M and $20M a side, each way: `5 + max(1, 8*sqrt($10M/ADV)) + 0.6 * daily volatility in bps * sqrt(trade/ADV)` bps, where ADV is 30-day median volume.

CALM and AGE alone are reported as mean and t only and can earn nothing. No rank correlation is reported: in synthetic data with no edge, the volatility signal's t was about 5. Nothing else is computed: no other windows, floors, holds or weights.

## 12. What the test can and cannot find
From 2,000 synthetic histories of 310 weeks. The weekly standard deviation was 3.5% of a side. A noisier real book needs a proportionally larger edge.

| True result after costs | PASS | NOT PROVEN | FAIL |
|---|---|---|---|
| No edge at all, three signals | 0% | 9% | 91% |
| No edge at all, funding | 0% | 3% | 97% |
| Sharpe 0.5 (0.24% a week) | under 1% | 75% | 25% |
| Sharpe 0.9 (0.45%) | 6% | 87% | 7% |
| Sharpe 1.35 (0.67%) | 30% | 68% | 2% |
| Sharpe 1.8 (0.88%) | 66% | 33% | 1% |
| Sharpe 2.2 (1.09%) | 87% | 13% | 0% |

The Sharpe rows are for the three-signal book; the funding book is similar. A large edge that died at the end of 2023 clears condition 1 in about 80% of runs and passes in under 1%. "Not proven" does not mean "no edge".

## 13. Gates, run before any score
- **G0 data**
  - `scripts/check_panel_long.py` passes: every contract the exchange or its archive lists is in the store, known dead contracts end on the right day, and there are no unexplained holes, unit breaks or percent-sized funding.
  - A contract that check refuses may be left out only if it is named with its reason in `research/outside/ls2_classes.json` before the gates run. At most 1% of crypto contracts may be.
  - November 2026 closes match `data/panel_xs` within 0.01% on at least 99% of shared name-days.
  - Rule 6 removes at most 5% of otherwise eligible name-weeks in each calendar year.
  - At least 250 Mondays have 40 or more eligible names.
  - Any one-day move above 4x or below a quarter inside one contract life is listed and kept as a real move.
- **G1 look-ahead.** On 20 random Mondays, replacing everything after `t` changes no eligibility, risk estimate, signal, pick or weight.
- **G2 placebo.** 2,000 random scores with weekly persistence 0.85 run through the whole pipeline on real returns, with the settlement and missing-funding charges off.
  - The mean before trading costs is within 3 standard errors of 0.
  - |t| before trading costs is above 1.96 in 2% to 9% of runs.
  - t after costs is 3.6 or more in at most 0.5% of runs.
- **G3 planted edge.** Scores are drawn fresh each week. Raising every long's return between entry and exit by 1 point and lowering every short's by 1 point must raise the weekly mean by 2.00 points, ±0.10, when both sides are full. The same change placed only between signal and entry, or only after exit, must move it by 0.10 or less. The two charges are off here too.

If a gate fails, fix the cause and rerun the gates. Every gate run is kept.

## 14. One run
- The score runs only when the newest gates record passed with the same code hash and data hash, and no score record exists.
- It prints no return figure until the record is written. A crash before that allows a rerun.
- A bug found later allows one corrected run. It needs a test that fails without the fix and does not mention the result. Both records stay published and the count rises by 4.

---

# Part 2. The paper desk

## 15. Which rule it holds
One rule at a time, in this order:
1. Three-signal book if PASS
2. Funding book if PASS
3. Three-signal book if NOT PROVEN
4. Funding book if NOT PROVEN
5. Nothing: the desk goes flat

Until LS2 has a verdict the desk holds the current board's list (`ALT_LS`), labelled "Failed its history test". That rule needed the same sign in three periods and a validation t of 2.5. It got -0.25%, +0.19% (t 0.18) and +1.68% a week, and those periods are closed.

A change of rule starts a new epoch, with its own index at 100 and its own count of weeks.

| Label | When |
|---|---|
| Failed its history test | ALT_LS |
| Not proven | LS2 verdict NOT PROVEN |
| On trial | LS2 verdict PASS |
| Confirmed live | A bar in section 17 was crossed |

## 16. Size and accounting
- The desk holds the weights of section 8 times one scale: **10% of the book a side**. The largest position is 1.25% of the book. A list shorter than 8 names a side gives a smaller book, not bigger bets.
- The worst one-week squeeze seen in this data was AKE, up 799% in July 2026. A short repeating it at full size costs about 10% of the book.
- Costs, funding and settlement follow section 9. Units are fixed at entry and marked daily.
- Targets are frozen before the Tuesday close. If they are not, the old book exits on schedule, the desk stays flat and the week counts as missed. Nothing is back-filled.
- Exits are by time only. There is no stop-loss, because none has been tested.

## 17. Judging the live record
Only weeks frozen on time count. The measure is the weekly net result. t is the mean over its standard error.

| Weeks | Confirmed if t is at least | Stopped if the mean is at or below 0 |
|---|---|---|
| 26 | 4.05 | no |
| 52 | 2.86 | yes |
| 78 | 2.34 | yes |
| 104 | 2.02 | yes |

These bars hold the total false-confirmation rate near 2.5%. If week 104 ends with neither, the label stays and the owner decides.

| True Sharpe | Confirmed by 104 weeks | Stopped | Still open |
|---|---|---|---|
| 0 | 3% | 65% | 32% |
| 1 | 31% | 20% | 49% |
| 2 | 81% | 3% | 16% |

**Brake:** if the book closes a day 10% or more below its peak, everything exits at the next close. This is a disaster brake, not evidence about the rule.

After any stop, only the owner restarts the desk, through a pull request that opens a new epoch. Size never rises by itself.

ALT_LS is judged by the same table, but confirmation would not change its label: it has already failed its test.
