# Generated candidates

Produced 2026-11-05 because the queue had five items, below the eight-item floor in section 2 of the research loop. Scored 0 to 5 on prior, data, novelty, reach and cost. Nothing here is tested in this run. Each candidate states its hypothesis, rule, horizon, pass criterion and expected independent n.

Rejected cells already in the log are not regenerated. The options family, Fear and Greed, basket funding z-score, liquidations and the long/short ratio all have verdicts, so none of them reappears under the same transform and target.

## Ranked

1. btc_funding_persistence_top. Score 19 (prior 5, data 4, novelty 4, reach 4, cost 2).
Hypothesis: a run of days with BTC funding above its own trailing 80th percentile marks crowding that precedes a damaging drawdown, and persistence is a different signal from the level percentile already rejected. Rule: the factor is the count of consecutive days, ending yesterday, on which the BTC 7-day average funding sat above its own trailing one-year 80th percentile. The extreme is a streak of 5 or more days, with neighbours of 3 and 7. The label is the amended top event: candidate days within 5 percent of the 60-day high, and a top is a 20 percent drop within 30 days. Horizon: 30 days. Pass: lift above 1 in validation with the episode-bootstrap 90 percent interval clear of 1, the train sign agrees, and at least 30 episodes across train and validation. Expected independent n: about 40 to 60 episodes on BTC since 2021, more once pooled. Depends on the C1 rerun for the labels.

2. btc_drawdown_90_bottom. Score 18 (prior 4, data 5, novelty 4, reach 3, cost 2).
Hypothesis: a deep drawdown from the 90-day high precedes a durable low, because capitulation clusters at lows and the price structure is already on disk. Rule: the factor is the close divided by the trailing 90-day high, lagged one bar, and the extreme is at or below the trailing one-year 10th percentile, with neighbours at the 5th and 15th. The label is the amended bottom event: candidate days within 5 percent of the 60-day low, and a bottom is a 20 percent rise within 30 days without a 7 percent dip. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 30 to 50 episodes on BTC. Depends on the C1 rerun.

3. btc_realized_vol_percentile_top. Score 17 (prior 4, data 5, novelty 3, reach 3, cost 2).
Hypothesis: realized volatility at its own trailing extreme precedes tops, because blow-off moves arrive with a vol spike, and the vol factor already in the score was tested against the 10-day return, not against the top event. Rule: 30-day realized vol, lagged one bar, at or above its trailing one-year 90th percentile, neighbours at the 85th and 95th. Label: the amended top event. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 30 to 50 episodes on BTC. Depends on the C1 rerun.

4. eth_btc_30d_conditioning. Score 16 (prior 4, data 5, novelty 4, reach 2, cost 1).
Hypothesis: the admitted momentum factor's edge is conditional on ETH outperforming or underperforming BTC, so the same factor should be reported inside terciles of the ETH/BTC 30-day return rather than pooled. Rule: split the existing btc_ret_30 quintile spread by the tercile of the ETH/BTC trailing 30-day return, lagged one bar, and compare the spread inside each tercile against the unsplit spread. Horizon: 10 days, non-overlapping. Pass: the spread keeps its sign in validation and test inside at least one tercile, and that tercile's spread exceeds the unsplit spread in both. Expected independent n: about 20 per tercile per period, which is thin, so a cell under 30 observations is reported and not quoted.

5. stablecoin_supply_30d_bottom. Score 15 (prior 4, data 1, novelty 5, reach 4, cost 1).
Hypothesis: a rising stablecoin supply is dry powder and should precede bottoms, and no verdict exists for it because the series is not on disk. Rule: 30-day percent change in total stablecoin supply from DefiLlama, lagged one bar, at or above its trailing one-year 90th percentile. Label: the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1, after a reachability check and a verify_panel pass on the series. Expected independent n: about 30 episodes. This is a D6 item in disguise and should be pulled before it is tested.

6. btc_volume_down_day_share_bottom. Score 14 (prior 3, data 5, novelty 3, reach 2, cost 1).
Hypothesis: a run of down days on rising volume marks capitulation and precedes a bottom. Rule: the share of the last 7 days that closed down and had volume above their own trailing 30-day median, lagged one bar, extreme at or above the trailing one-year 90th percentile. Label: the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 30 to 50 episodes.

## Disproof, this week's pair

7. disproof_btc_ret_30_weekly. Score 13 (prior 3, data 5, novelty 3, reach 2, cost 0).
Hypothesis: the admitted momentum factor is an artifact of the daily horizon, and it should lose its sign on weekly bars. Rule: the same quintile spread as the weekly retest, on weekly closes, horizon 2 weeks, non-overlapping by construction. Pass for the factor: the sign holds in both halves. A flip demotes it. Expected independent n: about 25 per half, below 40, so the result is reported as thin either way.

8. disproof_eth_funding_second_asset. Score 12 (prior 3, data 4, novelty 2, reach 2, cost 1).
Hypothesis: the ETH funding factor in the score is an ETH-specific artifact and should flip on SOL. Rule: the same 30-day z-score quintile spread, horizon 10 days, non-overlapping, on SOL instead of ETH. Pass for the factor: the sign holds in both halves on SOL. Expected independent n: about 40 per half where SOL history exists.

## Not generated, and why

- Anything in the options family, Fear and Greed, basket funding, liquidations or the long/short ratio. Each has a verdict and would need a new transform or target, which the candidates above already change where they touch the same family.
- A cross-sectional candidate on the full universe. D1 is not finished, and a candidate that needs it would score low on data and cost.

## Added 2026-11-16

The queue had fallen to one item, and that item needs a pull, so two candidates were added from series already on disk. Neither is tested in this run. btc_volume_down_day_share_bottom, which was already in the queue, cannot be scored: the market panel has no volume column, and the only BTC volume series on disk starts 2022-10-06, which leaves the train period short. It stays queued and is marked blocked on data.

9. btc_funding_gap_bottom. Score 15 (prior 4, data 5, novelty 3, reach 2, cost 1).
Hypothesis: BTC funding running hot against ETH funding marks leverage concentrated in BTC, and that crowding precedes a bottom in BTC rather than a top, because the positioning family already failed on the top label. This is the change of the gap, not the level, which is what was rejected before. Rule: the factor is the 7-day change in the BTC minus ETH funding gap, lagged one bar, and the extreme is at or above its own trailing one-year 90th percentile, with neighbours at the 85th and the 95th. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1 of the 2026-11-05 list. Expected independent n: about 30 to 50 episodes on BTC, which is thin. Assets: BTC, and ETH as the second asset.

10. eth_drawdown_90_bottom. Score 14 (prior 3, data 5, novelty 4, reach 1, cost 1).
Hypothesis: the BTC drawdown cell was insufficient at 10 fires, and the same measure on ETH may have enough episodes to be scored, which the BTC cell never reached. Rule: the close divided by the trailing 90-day high, lagged one bar, at or below its own trailing one-year 10th percentile, neighbours at the 5th and the 15th. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 30 to 50 episodes on ETH. This extends the 2026-11-16 btc_drawdown_90_bottom verdict, which was insufficient, not a rejection, and it changes the asset.

## Added 2026-11-16, second pass

The queue had fallen to one scoreable item after btc_funding_gap_bottom was scored. stablecoin_supply_30d_bottom still needs a pull, and a research run never pulls. Both candidates below use series already in data/panel.csv and neither is tested in this run.

11. btc_basis_gap_chg7_bottom. Score 14 (prior 3, data 5, novelty 4, reach 1, cost 1).
Hypothesis: the basis gap between BTC and ETH was rejected as a 10-day return spread, and the funding gap's level was rejected the same way, but the 7-day change of the basis gap has no verdict against the bottom event. A basis that widens in BTC while price sits near its lows is leverage arriving at a low, which is a different question from the return spread. Rule: the factor is the 7-day change in the BTC basis minus the ETH basis, lagged one bar, and the extreme is at or above its own trailing one-year 90th percentile, neighbours at the 85th and the 95th. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1 of the 2026-11-05 list. Expected independent n: about 30 to 50 episodes on BTC, which is thin. Assets: BTC, and ETH as the second asset. This extends the 2026-11-01 retest of basis_gap_btc_eth, which was rejected on the 10-day return, by changing the transform and the target.

12. eth_btc_ratio_z90_bottom. Score 13 (prior 3, data 5, novelty 3, reach 1, cost 1).
Hypothesis: ETH weakening against BTC marks a risk-off tape, and that weakness at a BTC low should precede a bottom if the rotation story is real. The ratio's 90-day z-score is already built in regime_tester/factors.py and has no verdict against the bottom event. Rule: the ETH close divided by the BTC close, its trailing 90-day z-score lagged one bar, at or below its own trailing one-year 10th percentile, neighbours at the 5th and the 15th. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 30 to 50 episodes on BTC, which is thin. Assets: BTC, and ETH as the second asset.


## Added 2026-11-16, third pass

The queue had fallen to two scoreable items after btc_basis_gap_chg7_bottom was scored. stablecoin_supply_30d_bottom and btc_oi_share_chg7_top both wait on data, and a research run never pulls. Neither candidate below is tested in this run.

13. btc_vol_change_7d_bottom. Score 13 (prior 3, data 5, novelty 3, reach 1, cost 1).
Hypothesis: the level of realized vol was insufficient against the top event, and a falling vol after a spike is the capitulation shape, which is a different transform and a different target. Rule: the 7-day percent change in BTC 14-day realized vol, lagged one bar, at or below its own trailing one-year 10th percentile, neighbours at the 5th and the 15th. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1 of the 2026-11-05 list. Expected independent n: about 30 to 50 episodes on BTC, which is thin. Assets: BTC, and ETH as the second asset. This extends the 2026-11-16 btc_realized_vol_percentile_top verdict, which was insufficient, not a rejection, by changing the transform and the target.

14. btc_oi_share_chg7_top. Score 12 (prior 3, data 2, novelty 4, reach 2, cost 1).
Hypothesis: BTC taking a rising share of open interest marks leverage concentrating in the leader, which should precede a top rather than a bottom. The level of the share has no verdict, and the change is the transform that has not been tried. Rule: the 7-day change in btc_oi_share, lagged one bar, at or above its own trailing one-year 90th percentile, neighbours at the 85th and the 95th. The label is the amended top event. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 20 episodes, below 40, because the series starts 2022-09-09 and the train period is short. Marked insufficient by design and blocked on data until the series is longer or the universe is pooled.


## Added 2026-11-16, fourth pass

The queue had fallen to one scoreable item after eth_btc_ratio_z90_bottom was scored. stablecoin_supply_30d_bottom needs a pull and btc_oi_share_chg7_top starts 2022-09-09, so both stay blocked. Neither candidate below is tested in this run.

15. btc_funding_level_pct_bottom. Score 14 (prior 4, data 5, novelty 2, reach 2, cost 1).
Hypothesis: funding at a washed-out low marks capitulation, and the level that was rejected against the 10-day return has no verdict against the bottom event. The change of the funding gap was insufficient on 2026-11-16, so this changes the measure and the target. Rule: the BTC funding close, lagged one bar by the percentile, at or below its own trailing one-year 10th percentile, neighbours at the 5th and the 15th. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1 of the 2026-11-05 list. Expected independent n: about 30 to 50 episodes on BTC, which is thin. Assets: BTC, and ETH as the second asset. This extends the rejected raw funding level by changing the target.

16. btc_alt_dispersion_z90_top. Score 12 (prior 3, data 5, novelty 2, reach 1, cost 1).
Hypothesis: alt dispersion blowing out marks a late-cycle tape, and the same series flipped sign on the 10-day return, so the top event is a different question rather than a retry. Rule: the trailing 90-day z-score of dispersion_14, lagged one bar, at or above its own trailing one-year 90th percentile, neighbours at the 85th and the 95th. The label is the amended top event. Horizon: 30 days. Pass: the same bar as item 1. Expected independent n: about 30 to 50 episodes on BTC, which is thin. Assets: BTC, and ETH as the second asset. This extends the 2026-11-01 rejection of dispersion_14, which flipped on the 10-day return, by changing the target.

## Added 2026-11-17

The queue had fallen to one item that is not a single-asset BTC or ETH event cell, and that item is blocked on a pull. A research run never pulls, and this run does not generate single-asset BTC or ETH event cells. Both candidates below are pooled, both use series already on disk, and neither is tested in this run. data/universe.csv holds 2,731 names, 838 of them with a first bar on or before 2024-06-30 and a span of at least 400 days, which is the count behind the expected n.

17. pooled_drawdown_90_bottom. Score 14 (prior 4, data 4, novelty 4, reach 1, cost 1).
Hypothesis: the close over the trailing 90-day high was insufficient as a bottom detector on BTC (10 fires) and on ETH (14 fires), and the same rule pooled across the point-in-time universe is the only way that cell can reach 30 episodes. Pooling changes the universe, which is what the single-name cells never had. Rule: for each name in data/panel_xs that has a close on that date, the factor is the close divided by the trailing 90-day high of closes, and the value used at day t is the prior bar's, so bar t itself never enters. The extreme is that value at or below the name's own trailing one-year 10th percentile, neighbours at the 5th and the 15th. A fire is an extreme reading on a bottom candidate day for that name. Episodes are counted once per overlapping window across names, never once per name. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1 of the 2026-11-05 list, on the pooled count. Expected independent n: above 30 pooled windows, because 838 names span the train cut; a window shared by many names still counts as one. Marked survivor-biased until the universe is built from the exchange archive listing rather than today's listings applied backward. This extends the 2026-11-16 btc_drawdown_90_bottom and eth_drawdown_90_bottom verdicts, both insufficient, by changing the universe.

18. pooled_funding_pct_bottom. Score 13 (prior 4, data 4, novelty 3, reach 1, cost 1).
Hypothesis: funding at a washed-out low was insufficient as a bottom detector on BTC (4 fires) and on ETH (7 fires), and the level that was rejected against the 10-day return has no verdict against the bottom event on the pooled universe. Pooling changes the universe. Rule: for each name in data/panel_xs with a funding_rate on that date, the factor is the funding close, and the value ranked at day t is the prior bar's. The extreme is at or below the name's own trailing one-year 10th percentile, neighbours at the 5th and the 15th. A fire is an extreme reading on a bottom candidate day for that name. Episodes are counted once per overlapping window across names. The label is the amended bottom event. Horizon: 30 days. Pass: the same bar as item 1 of the 2026-11-05 list, on the pooled count. Expected independent n: above 30 pooled windows. A missing funding value leaves that name out that day rather than filling it with zero. Marked survivor-biased on the same basis as item 17. This extends the 2026-11-17 btc_funding_level_pct_bottom verdict, which was insufficient, and the rejected raw funding level, by changing the universe and the target.

## Added 2026-11-18

The queue's next scoreable item is C8. Liquidations were rejected as a level against the 10-day return, so this changes the transform and the horizon. Not scored in the line that writes it.

19. c8_liquidation_cascade. Score 13 (prior 3, data 5, novelty 3, reach 2, cost 0).
Hypothesis: a day whose liquidations are extreme relative to their own history is a forced unwind, and the days after it should differ from ordinary days at 1 to 5 days. The level of liquidations was rejected against the 10-day return, so this uses a flag and a shorter horizon. Rule: for each name in data/raw/coinalyze_liquidation-history.json, liquidations are the sum of the long and short fields, and the 3-day sum at day t uses only bars up to and including the prior bar. The flag fires when that sum exceeds the 95th percentile of its own trailing 90-day history, the window ending at the prior bar, with at least 30 days of history. Neighbours are the 90th and the 99th percentile. A missing side leaves the day out rather than treating it as zero. Assets: BTC alone, and the 20 names pooled, one row per name per day. Horizon: 1, 3 and 5 days. The forward return is the close at t+h over the close at t, minus one, net of the round trip. The panel has no USD open interest, so every row takes the thin tier, and the funding carry is subtracted where funding exists and left missing where it does not. Pass: the flagged-minus-unflagged spread keeps its sign in validation and in test, on BTC and on the pooled names, with a non-overlapping t-stat of at least 2 on the independent sample, and both neighbours keep the sign. Expected independent n: about 150 non-overlapping 5-day windows per period on BTC, fewer flagged. A cell under 30 independent observations is reported and not quoted.

## Added 2026-11-20

The queue's next scoreable item is C9, reopened because the prior file was written by hand and the carry was understated. Not scored in the line that writes it.

20. c9_cross_sectional_momentum. Score 13 (prior 4, data 5, novelty 2, reach 2, cost 0).
Hypothesis: 2 to 4 week cross-sectional momentum, long the winners and short the losers with a weekly rebalance, earns a positive spread net of per-leg costs and carry on the point-in-time universe, and that spread keeps its sign in validation and in test. The prior run filtered the ranking on the forward return and divided funding by 10,000, which understated the carry by about 100 times, so this run ranks on the lagged return only and divides funding by 100. Rule: the signal at day t is close[t-1] / close[t-1-lookback] - 1, lookbacks 14 and 28, so the bar being scored never enters the signal. The book rebalances every 7th date, long the top decile and short the bottom decile, equal weight, one row per coin, the file with the longer history when a coin is listed on more than one exchange, and only on names whose span covers that date. A name whose span has ended is absent. Horizons are 7, 14 and 28 days, and the forward return is close[t+horizon] / close[t] - 1. The stride equals the shortest horizon, so the reported sample does not overlap. Costs are the thin-tier round trip on each leg, because this panel has no USD open interest for the live names, and the result says so. Carry is the funding inside the holding window, the close divided by 100, signed by the side: a long pays positive funding and a short receives it. A name with no funding value is left out of both deciles, and a date whose known-carry decile falls below ten names is dropped and counted, never scored as a zero carry. Periods are train through 2024-06-30, validation from 2024-07-01 through 2025-12-31, and test from 2026-01-01. The t-stat is the mean spread over its standard error on the non-overlapping dates. Pass: every cell keeps its sign in validation and in test with at least 40 independent dates in each, and the non-overlapping t-stat reaches 2 in validation. A cell under 40 dates is insufficient, not rejected. Panel: data/panel_xs, which holds the stopped names. Expected independent n: about 70 weekly dates in validation and about 40 in test.

## Added 2026-11-21
The backlog had no item left without a verdict and no build item pending. These two are the strongest measures in results/sweeps/2026-11-19_xs_vec.csv, one cell per measure, after dropping the long/short ratio and the funding persistence family, both of which already have verdicts. Neither is scored in this run.

21. xs_bb_pct_xs_rank_below_20_ret_10. Train t-stat -4.5369 on 102 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of bb_pct at this extreme precedes a lower forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is -0.016486.
Rule: cell bb_pct|xs_rank|below|20|ret_10|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, names below 20,000,000 dollars of prior-bar open interest dropped, net of per-leg costs and carry. A missing carry drops the date. The feature is lagged one bar.
Horizon: 10 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 102 on 234 names; the held-out halves are shorter.

22. xs_bb_width_xs_rank_above_95_rel_1. Train t-stat 4.3692 on 1033 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of bb_width at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is 0.005603.
Rule: cell bb_width|xs_rank|above|95|rel_1|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, names below 20,000,000 dollars of prior-bar open interest dropped, net of per-leg costs and carry. A missing carry drops the date. The feature is lagged one bar.
Horizon: 1 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 1033 on 234 names; the held-out halves are shorter.

## Added 2026-11-22
Every backlog item without a verdict is blocked, and no build item is pending. These two are the strongest measures left in results/sweeps/2026-11-19_xs_vec.csv, one cell per measure, after dropping the long/short ratio, the funding persistence family, and bb_pct and bb_width, which were scored on 2026-11-22. Neither is scored in this run.

23. xs_td_setup_chg_3_above_80_ret_3. Train t-stat -4.0625 on 321 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of td_setup at this extreme precedes a lower forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is -0.004827.
Rule: cell td_setup|chg_3|above|80|ret_3|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, names below 20,000,000 dollars of prior-bar open interest dropped, net of per-leg costs and carry. A missing carry drops the date. The feature is lagged one bar.
Horizon: 3 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 321 on 234 names; the held-out halves are shorter.

24. xs_roc_12_xs_rank_above_95_rel_1. Train t-stat 3.9351 on 1044 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of roc_12 at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is 0.005273.
Rule: cell roc_12|xs_rank|above|95|rel_1|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, names below 20,000,000 dollars of prior-bar open interest dropped, net of per-leg costs and carry. A missing carry drops the date. The feature is lagged one bar.
Horizon: 1 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 1044 on 234 names; the held-out halves are shorter.

## Added for the weekly round

The weekly job tests up to three candidates. The backlog's next scoreable cells were already scored this morning (G21 to G24, all rejected or insufficient). These three are the strongest measures left in results/sweeps/2026-11-19_xs_vec.csv, one cell per measure, after dropping ls_ratio_level, funding persistence, bb_pct, bb_width, td_setup and roc_12, each of which already has a verdict. None is scored in this section.

25. xs_ls_ratio_chg_7_xs_rank_above_90_rel_3. Train t-stat -3.7320 on 289 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of ls_ratio_chg_7 at this extreme precedes a lower forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is -0.005172.
Rule: cell ls_ratio_chg_7|xs_rank|above|90|rel_3|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, the 234 names the train row was scored on, net of the thin-tier round trip. The feature is the 7-day change in the long/short ratio, ranked across names, lagged one bar. rel_3 equals ret_3 inside a same-day rank, because subtracting BTC's return from every name on one date cancels in the spread, and the spread scored is that one.
Horizon: 3 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 289 on 234 names; the held-out halves are shorter.

26. xs_basis_chg_7_xs_rank_below_10_rel_1. Train t-stat 3.5086 on 922 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of basis_chg_7 at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is 0.003395.
Rule: cell basis_chg_7|xs_rank|below|10|rel_1|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, the 234 names the train row was scored on, net of the thin-tier round trip. The feature is the 7-day change in basis, ranked across names, lagged one bar. rel_1 equals ret_1 inside a same-day rank, and the spread scored is that one.
Horizon: 1 day, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 922 on 234 names; the held-out halves are shorter.

27. xs_wma_20_chg_3_above_95_ret_1. Train t-stat 3.6222 on 1034 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of wma_20 at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread is 0.004991.
Rule: cell wma_20|chg_3|above|95|ret_1|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, one row per coin, the 234 names the train row was scored on, net of the thin-tier round trip. The feature is the 3-day change in the 20-day weighted moving average, lagged one bar.
Horizon: 1 day, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 1034 on 234 names; the held-out halves are shorter.

## Next ten, drafted for the queue

The weekly round scored items 25 to 27 and rejected all three. These eight are the strongest measures left in results/sweeps/2026-11-19_xs_vec.csv, one cell per measure, after dropping every measure that already has a verdict. None is scored here. The train figures are read from that file and are the reason the cell was queued, not a result.

28. xs_obv_xs_rank_below_10_ret_10. Train t-stat -3.5093 on 54 independent dates.
Rule: cell obv|xs_rank|below|10|ret_10|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, the 234 names the train row was scored on, net of the thin-tier round trip, feature lagged one bar. Horizon 10 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected.

29. xs_ema_21_chg_3_above_95_ret_1. Train t-stat 3.3735 on 1033 independent dates.
Rule: cell ema_21|chg_3|above|95|ret_1|pit_cross_section|none|daily. A percent change is cut at that date's cross-sectional percentile, as the sweep cuts it. Otherwise the same panel, cost and lag as item 28. Horizon 1 day. Same pass rule.

30. xs_mayer_multiple_z_30_above_90_rel_1. Train t-stat 3.3296 on 698 independent dates.
Rule: cell mayer_multiple|z_30|above|90|rel_1|pit_cross_section|none|daily. A z-score is cut at the normal quantile of the percentile, as the sweep cuts it. rel_1 equals ret_1 inside a same-day rank. Horizon 1 day. Same pass rule.

31. xs_sma_20_chg_3_above_95_rel_1. Train t-stat 3.2467 on 1034 independent dates.
Rule: cell sma_20|chg_3|above|95|rel_1|pit_cross_section|none|daily. Same cut, panel, cost and lag as item 29. Horizon 1 day. Same pass rule.

32. xs_force_13_z_30_below_20_rel_1. Train t-stat -3.2076 on 825 independent dates.
Rule: cell force_13|z_30|below|20|rel_1|pit_cross_section|none|daily. Same cut as item 30. Horizon 1 day. Same pass rule.

33. xs_ema_50_raw_below_10_ret_1. Train t-stat 3.0356 on 1007 independent dates.
Rule: cell ema_50|raw|below|10|ret_1|pit_cross_section|none|daily. A raw level is cut at that date's cross-sectional percentile. Horizon 1 day. Same pass rule.

34. xs_sma_50_raw_below_10_ret_1. Train t-stat 3.0187 on 1007 independent dates.
Rule: cell sma_50|raw|below|10|ret_1|pit_cross_section|none|daily. Same cut, panel, cost and lag as item 33. Horizon 1 day. Same pass rule.

35. xs_oi_on_down_days_pct_252_below_10_rel_1. Train t-stat 3.0129 on 893 independent dates.
Rule: cell oi_on_down_days|pct_252|below|10|rel_1|pit_cross_section|none|daily. The percentile is the measure's own trailing rank, lagged one bar. Horizon 1 day. Same pass rule.

## Added 2026-11-29, weekly round, before any number

The weekly job tests up to three candidates. Items 28 to 32 are already scored and closed. Items 33 to 35 are closed neighbours of those (ema_50 of ema_21, sma_50 of sma_20, and oi_on_down_days already has a family verdict), so they are not retried. These three are the strongest measures left in results/sweeps/2026-11-19_xs_vec.csv, one cell per measure, after dropping every measure that already has a verdict or is a closed neighbour. None is scored in this section. The train figures are read from that file and are the reason the cell was queued, not a result.

36. xs_tsi_xs_rank_above_80_rel_3. Train t-stat 2.9523 on 339 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of tsi at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread in that file is 0.005657.
Rule: cell tsi|xs_rank|above|80|rel_3|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, the 234 names the train row was scored on, net of the thin-tier round trip, feature lagged one bar. rel_3 equals ret_3 inside a same-day rank, because subtracting BTC's return from every name on one date cancels in the spread, and the spread scored is that one.
Horizon: 3 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected. Expected independent n: the train count is 339 on 234 names; the held-out halves are shorter.

37. xs_rsi_14_xs_rank_above_90_rel_1. Train t-stat 2.8500 on 1042 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of rsi_14 at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread in that file is 0.002732.
Rule: cell rsi_14|xs_rank|above|90|rel_1|pit_cross_section|none|daily. Same panel, cost and lag as item 36. rel_1 equals ret_1 inside a same-day rank, and the spread scored is that one.
Horizon: 1 day, non-overlapping. Same pass rule. Expected independent n: the train count is 1042 on 234 names; the held-out halves are shorter.

38. xs_macd_pct_252_above_95_ret_1. Train t-stat 2.6336 on 582 independent dates, read from results/sweeps/2026-11-19_xs_vec.csv.
Hypothesis: the cross-sectional reading of macd at this extreme precedes a higher forward return on the point-in-time universe, and the edge keeps its sign out of sample. The train spread in that file is 0.003691.
Rule: cell macd|pct_252|above|95|ret_1|pit_cross_section|none|daily. The percentile is the measure's own trailing rank over 252 bars, lagged one bar, cut at 95. Same panel and cost as item 36. Horizon 1 day. Same pass rule. Expected independent n: the train count is 582 on 234 names; the held-out halves are shorter.

## Next five, drafted after the 2026-11-29 weekly round

The weekly round scored items 36 to 38 and rejected all three. These five are the measures left in results/sweeps/2026-11-19_xs_vec.csv with a train t-stat above 2 and at least 40 independent dates, one cell per measure, after dropping every measure that already has a verdict or is a closed neighbour of one. None is scored here. The train figures are read from that file and are the reason the cell was queued, not a result. The file holds no further measure past these five.

39. xs_kst_raw_below_5_ret_10. Train t-stat -2.7580 on 100 independent dates.
Rule: cell kst|raw|below|5|ret_10|pit_cross_section|none|daily, scored on data/panel_xs_laevitas, the 234 names the train row was scored on, net of the thin-tier round trip, feature lagged one bar. A raw level is cut at that date's cross-sectional percentile. Horizon 10 days, non-overlapping. Pass: the spread keeps its sign in validation and in test, the non-overlapping t-stat reaches 2 in both, and each holds at least 40 independent dates. Below 40 is insufficient. A sign flip is rejected.

40. xs_pi_cycle_persistence_above_95_ret_10. Train t-stat -2.7185 on 70 independent dates.
Rule: cell pi_cycle|persistence|above|95|ret_10|pit_cross_section|none|daily. Same panel, cost and lag as item 39. Horizon 10 days. Same pass rule.

41. xs_trix_acceleration_above_95_ret_3. Train t-stat 2.6355 on 335 independent dates.
Rule: cell trix|acceleration|above|95|ret_3|pit_cross_section|none|daily. Same panel, cost and lag as item 39. Horizon 3 days. Same pass rule.

42. xs_dpo_20_pct_252_below_10_ret_1. Train t-stat 2.4927 on 556 independent dates.
Rule: cell dpo_20|pct_252|below|10|ret_1|pit_cross_section|none|daily. The percentile is the measure's own trailing rank, lagged one bar. Horizon 1 day. Same pass rule.

43. xs_macd_signal_xs_rank_below_20_ret_10. Train t-stat 2.4817 on 101 independent dates.
Rule: cell macd_signal|xs_rank|below|20|ret_10|pit_cross_section|none|daily. Same panel, cost and lag as item 39. Horizon 10 days. Same pass rule.
