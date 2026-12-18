"""LS2, the long/short study: signals, scores, books, statistics, gates and verdict, as pure functions.

The rules are research/outside/LS2_PREREG.md, and "§" below means its sections. Who is in, the risk estimates, the picks,
the weights and the accounting are regime_tester/ls_core.py's, which the paper desk uses too; nothing of it is repeated
here. This file reads and writes nothing: scripts/ls2_run.py does. The same Bars give the same answer on every call, the
random parts included: every draw starts from SEED.

A run in order:
  mondays, monday      every signal Monday with its tradeable and eligible names (§2, §4, §5)
  signals, scores      §6 and §7: one score a name for each of the four rankings in BOOKS
  chain                the books those scores pick, last week's names held by the band (§8)
  results              what they earn: one row a week, and each coin's part of it (§9)
  judge, report        the verdict (§10) and the figures (§11)
  gate_*               §13, run before any of the above is looked at

Units: weekly results are fractions of one full side; what report and the gates return is in percent of it (_pct), and one
percent is a "point". A Monday without 40 eligible names has no book: last week's is closed at that Tuesday's close, its
cost falls in the week it was held, and the next book starts with no held names.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import NamedTuple

import numpy as np
import pandas as pd

from regime_tester import ls_core as ls
from regime_tester.panel_long import SPLIT_DAYS

FIRST, LAST = "2021-01-04", "2026-12-07"  # the signal Mondays (§2)
LAST_EXIT = "2026-12-15"  # the last close the study reads
BOOKS = {"three": ("FUNDING", "CALM", "AGE"), "funding": ("FUNDING",), "calm": ("CALM",), "age": ("AGE",)}
JUDGED = ("three", "funding")  # the books with a verdict, in §15's order; the other two are reported as mean and t only
PERIODS = (("to Jun 2024", None, "2024-06-30"), ("Jul 2024 to Dec 2025", "2024-07-01", "2025-12-31"),
           ("2026", "2026-01-01", None))
RECENT = "2024-07-01"
T_ALL, T_RECENT, T_ALPHA, BEST_WEEKS = 3.6, 2.0, 2.0, 3  # §10
LAGS = 4
SEED = 20261217
BLOCK, DRAWS = 6, 10_000  # the bootstrap of the 95% interval
SIDES_USD = (0.25e6, 1e6, 5e6, 20e6)  # §11, capacity
WEEKS_A_YEAR = 52
PARTS = ("long_group", "long_pick", "short_group", "short_pick", "btc", "funding", "costs")

MIN_WEEKS, MAX_UNFUNDED, MAX_LEFT_OUT = 250, 0.05, 0.01  # G0
CLOSE_TOL, CLOSE_SHARE, OVERLAP = 1e-4, 0.99, ("2026-11-01", "2026-11-30")
LOOK_WEEKS = 20  # G1
RUNS, PERSISTENCE = 2000, 0.85  # G2
MEAN_SE, T_WIDE, T_WIDE_SHARE, T_PASS_SHARE = 3.0, 1.96, (0.02, 0.09), 0.005
POINT, PLANT_TOL = 0.01, 0.10  # G3: one point is a fraction of 0.01, the tolerance is in points
QUIET = 0.005  # a typical s under this, a fraction a day, is what a pegged price looks like
DAY = pd.Timedelta(days=1)
NOBODY = ((), ())


# ---------------------------------------------------------------- one Monday
@dataclass(frozen=True)
class Monday:
    t: pd.Timestamp
    risk: pd.DataFrame  # ls_core.risk: beta, gamma, s and adv, one row per tradeable name
    names: list  # the eligible ones, sorted
    s: pd.Series  # risk's s, clipped for the weights

    @property
    def counted(self):
        return len(self.names) >= ls.MIN_NAMES


class Choice(NamedTuple):
    """One week's book: the sides, best first, the signed weights and the BTC hedge, in units of one full side."""
    longs: list
    shorts: list
    w: pd.Series
    h: float


def mondays(first=FIRST, last=LAST):
    return list(pd.date_range(first, last, freq="7D"))


def monday(bars, t):
    risk = ls.risk(bars, t)
    return Monday(pd.Timestamp(t), risk, ls.eligible(bars, t), ls.clip_s(risk["s"]) if len(risk) else risk["s"])


def signals(bars, at):
    """§6 for the eligible names; higher means long.

    FUNDING  minus the mean daily funding over the days t-6..t that are present
    CALM     minus s
    AGE      natural log of the days since the first traded day of the current listing
    """
    paid = bars.funding.loc[at.t - 6 * DAY:at.t, at.names]
    return pd.DataFrame({"FUNDING": -paid.mean(), "CALM": -at.risk["s"].reindex(at.names),
                         "AGE": np.log(ls.listed_days(bars, at.t).reindex(at.names).astype(float))}, index=at.names)


def ranked(values):
    """u = (rank - 0.5)/n - 0.5 down each column, average ranks for ties (§7 step 1)."""
    if values.isna().to_numpy().any():
        raise ValueError("a name without a value cannot be ranked")
    return (values.rank() - 0.5) / len(values) - 0.5


def neutral(u, risk):
    """What is left of each column of u after a regression across the names on a constant, beta and gamma, each clipped at
    its 2.5th and 97.5th percentile (§7 step 3). risk has the same rows as u."""
    x = np.column_stack([np.ones(len(u)), *(np.clip(risk[name], *np.percentile(risk[name], [2.5, 97.5]))
                                            for name in ("beta", "gamma"))])
    y = u.to_numpy(dtype=float)
    return pd.DataFrame(y - x @ np.linalg.lstsq(x, y, rcond=None)[0], index=u.index, columns=u.columns)


def scores(signal, at):
    """§7: {book: one score per eligible name}, as a frame with the four rankings of BOOKS as columns."""
    u = ranked(signal)
    return neutral(pd.DataFrame({book: u[list(parts)].mean(axis=1) for book, parts in BOOKS.items()}), at.risk.loc[at.names])


def choose(score, at, held=NOBODY):
    """The book of one Monday from one score per eligible name; held is last week's (longs, shorts)."""
    longs, shorts = ls.pick(score, *held)
    w = ls.weights(longs, shorts, at.s)
    return Choice(longs, shorts, w, ls.hedge(w, at.risk["beta"]))


def chain(weeks, score_of, hold=True):
    """{Monday: its Choice} for the counted Mondays in order. score_of(Monday) is the score; names are held over from the
    Monday a week earlier, and from nothing when that one had no book, or with hold=False."""
    out, held, last = {}, NOBODY, None
    for at in weeks:
        if at.counted:
            got = out[at.t] = choose(score_of(at), at, held if hold and last == at.t - 7 * DAY else NOBODY)
            held, last = (got.longs, got.shorts), at.t
    return out


# ---------------------------------------------------------------- what a book earned
class Result(NamedTuple):
    rows: pd.DataFrame  # one row per week: see results()
    coins: pd.DataFrame  # week x coin: each coin's part of the week's net; with rows.hedge they add up to it


def results(bars, weeks, chosen, charges=True):
    """What the books of chain() earned, week by week, in fractions of one side, gains positive.

    net, before    the result after everything, and before trading costs
    PARTS          net's split. btc is the hedge and the beta of both sides, funding has the charge for missing funding
                   days, costs is trading and the 5% of a settled contract
    hedge          the BTC position's own part of net; a coin's part is in coins, under the symbol of all its lives
    trading        the trading cost, as a positive number, and turnover, what was traded in coins
    size_0..       the trading cost at each of SIDES_USD a side under §11's capacity formula, positive
    n, k           eligible names, names a side
    The trade at an entry close belongs to the week it opens; closing a book for good, to the week it was held.
    """
    at, rows, coins, last = {one.t: one for one in weeks}, {}, {}, None
    closed = (pd.Series(dtype=float), 0.0)

    def trade(t, week, new, old):
        cost = ls.trade_cost(*new, *old, ls.median_volume(bars, t, new[0].index.union(old[0].index)))
        names = cost.index[:-1]
        size = (new[0].reindex(names, fill_value=0.0) - old[0].reindex(names, fill_value=0.0)).abs()
        hedge = float(cost.iloc[-1])
        rows[week]["trading"] += float(cost.sum())
        rows[week]["costs"] -= float(cost.sum())
        rows[week]["hedge"] -= hedge
        rows[week]["turnover"] += float(size.sum())
        for i, bps in enumerate(impact(bars, t, size)):
            rows[week][f"size_{i}"] += float((size * bps).sum()) / 1e4 + hedge
        coins[week] = coins[week].sub(cost.iloc[:-1], fill_value=0.0)

    def close(t):
        trade(t + 7 * DAY, t, closed, _drifted(bars, t, chosen[t]))

    for t, book in chosen.items():
        got = ls.week(bars, t, book.w, book.h, at[t].risk["beta"], charges)
        part = {name: got[name].to_numpy() for name in got}
        own = part["price"] + part["funding"] + part["charges"]
        lost = ls.SETTLE_CHARGE * np.abs(np.append(book.w.to_numpy(), 0.0)) * part["settled"] * bool(charges)
        longs, shorts = slice(0, len(book.longs)), slice(len(book.longs), len(book.w))
        rows[t] = {"long_group": part["group"][longs].sum(), "long_pick": part["pick"][longs].sum(),
                   "short_group": part["group"][shorts].sum(), "short_pick": part["pick"][shorts].sum(),
                   "btc": part["btc"].sum(), "funding": (part["funding"] + part["charges"] + lost).sum(),
                   "costs": -lost.sum(), "hedge": own[-1], "trading": 0.0, "turnover": 0.0,
                   **{f"size_{i}": 0.0 for i in range(len(SIDES_USD))}, "n": len(at[t].names), "k": len(book.longs)}
        coins[t] = pd.Series(own[:-1], index=book.w.index)
        follows = last == t - 7 * DAY
        if last is not None and not follows:
            close(last)
        trade(t, t, (book.w, book.h), _drifted(bars, last, chosen[last]) if follows else closed)
        last = t
    if last is not None:
        close(last)
    rows = pd.DataFrame.from_dict(rows, orient="index")
    rows.insert(0, "net", rows[list(PARTS)].sum(axis=1))
    rows.insert(1, "before", rows["net"] + rows["trading"])
    coins = pd.DataFrame.from_dict(coins, orient="index").fillna(0.0)
    return Result(rows, coins.T.groupby(lambda name: name.split("__life")[0]).sum().T)


def _drifted(bars, t, book):
    """(w, h) of Monday t's book as they stand at its exit close."""
    return ls.drifted(bars, t + 8 * DAY, t + DAY, book.w, book.h)


def impact(bars, t, size):
    """§11's capacity formula: for each of SIDES_USD a side, the cost of each trade one way, in bps, as Series like size.

    5 + max(1, 8 * sqrt($10M / ADV)) + 0.6 * daily volatility in bps * sqrt(trade / ADV). size is what is traded as a
    fraction of a side; ADV the 30-day median volume and the volatility the standard deviation of the daily returns over
    the 90 days through t, clipped as in §5, both known before the trade. BTC is left out: it pays its 6 bps at every size.
    """
    close = bars.close.loc[t - ls.WINDOW * DAY:t, size.index]
    daily = (close / close.shift(1) - 1).clip(-ls.CLIP, ls.CLIP).std() * 1e4
    adv = bars.volume_usd.loc[t - (ls.ADV_DAYS - 1) * DAY:t, size.index].median()
    fixed = 5 + np.maximum(1, 8 * np.sqrt(10e6 / adv))
    return [(fixed + 0.6 * daily * np.sqrt(size * side / adv)).where(size > 0, 0.0) for side in SIDES_USD]


def fifths(bars, at, score):
    """The mean price return, entry to exit, of each fifth of the eligible names by score, lowest first (§11)."""
    order = score.sort_index().sort_values(kind="stable").index
    moved = _unit(bars, at, order, charges=False)["price"]
    return [float(part.mean()) for part in np.array_split(moved.to_numpy()[:-1], 5)]


def _unit(bars, at, names, charges):
    """The week of a book that holds one full side of each name and of BTC: ls_core.week is linear, so any book's result
    without charges is its weights times this."""
    return ls.week(bars, at.t, pd.Series(1.0, index=names), 1.0, at.risk["beta"], charges)


def market(bars, t):
    """(BTC's return, the tradeable names' mean return minus it) from the entry to the exit close of Monday t's week."""
    e, x = t + DAY, t + 8 * DAY
    return float(bars.btc_close[x] / bars.btc_close[e] - 1), ls.alt_return(bars, e, x)


# ---------------------------------------------------------------- statistics
def nw_t(x, lags=LAGS):
    """The mean over its Newey-West standard error, along the last axis. NaN under two weeks or without any spread."""
    x = np.asarray(x, dtype=float)
    n = x.shape[-1]
    if n < 2:
        return np.full(x.shape[:-1], np.nan)[()]
    mean = x.mean(axis=-1)
    off = x - mean[..., None]
    var = (off * off).sum(axis=-1)
    for lag in range(1, min(lags, n - 1) + 1):
        var = var + 2 * (1 - lag / (lags + 1)) * (off[..., lag:] * off[..., :-lag]).sum(axis=-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(var > 0, mean * n / np.sqrt(np.where(var > 0, var, np.nan)), np.nan)[()]


def regress(net, btc, alts, lags=LAGS):
    """(alpha, its t, beta to BTC, beta to the alts) of net on a constant, BTC's weekly return and the alts' minus BTC's.
    The t is alpha over its Newey-West standard error, as in nw_t. NaN under six weeks."""
    net = np.asarray(net, dtype=float)
    x = np.column_stack([np.ones(len(net)), np.asarray(btc, dtype=float), np.asarray(alts, dtype=float)])
    if len(net) < 6:
        return (float("nan"),) * 4
    slopes = np.linalg.lstsq(x, net, rcond=None)[0]
    part = x * (net - x @ slopes)[:, None]
    middle = part.T @ part
    for lag in range(1, min(lags, len(net) - 1) + 1):
        cross = part[lag:].T @ part[:-lag]
        middle += (1 - lag / (lags + 1)) * (cross + cross.T)
    bread = np.linalg.pinv(x.T @ x)
    var = (bread @ middle @ bread)[0, 0]
    t = float(slopes[0] / math.sqrt(var)) if var > 0 else float("nan")
    return float(slopes[0]), t, float(slopes[1]), float(slopes[2])


def interval(x):
    """The 95% interval of the mean: a circular block bootstrap with BLOCK weeks a block and DRAWS draws (§11)."""
    x = np.asarray(x, dtype=float)
    blocks = math.ceil(len(x) / BLOCK)
    starts = np.random.default_rng(SEED).integers(0, len(x), size=(DRAWS, blocks))
    days = ((starts[:, :, None] + np.arange(BLOCK)) % len(x)).reshape(DRAWS, -1)[:, :len(x)]
    return tuple(float(v) for v in np.percentile(x[days].mean(axis=1), [2.5, 97.5]))


def drawdown(x):
    """The largest fall of the running sum below its own peak, counted from a start at zero; a positive number."""
    path = np.concatenate([[0.0], np.cumsum(np.asarray(x, dtype=float))])
    return float((np.maximum.accumulate(path) - path).max())


# ---------------------------------------------------------------- verdict (§10) and report (§11)
def judge(net, btc, alts, coins):
    """(verdict, the five conditions as {text, ok}) of one book.

    net, btc, alts   by signal Monday: the weekly net result, BTC's return and the alts' minus BTC's, fractions
    coins            each coin's part of net summed over all weeks; the best one is the largest
    """
    net = net.sort_index()
    recent, year = net[net.index >= RECENT], net[net.index >= "2026-01-01"]
    t_all, t_recent = float(nw_t(net)), float(nw_t(recent))
    t_alpha = regress(net, btc.loc[net.index], alts.loc[net.index])[1]
    weeks = float(net.sort_values().iloc[:-BEST_WEEKS].mean())
    coin = float((net.sum() - (coins.max() if len(coins) else 0.0)) / len(net))
    percent = lambda mean: f"{mean * 100:+.{decimals(mean * 100, lambda one: one > 0)}f}%"  # noqa: E731
    tests = (
        (f"t after costs of at least {T_ALL:g} over all weeks: {t_text(t_all, T_ALL)}", t_all >= T_ALL),
        (f"t after costs of at least {T_RECENT:g} since July 2024: {t_text(t_recent, T_RECENT)}", t_recent >= T_RECENT),
        (f"Mean above zero in 2026: {percent(year.mean())} a week", year.mean() > 0),
        (f"Mean above zero without the best {BEST_WEEKS} weeks: {percent(weeks)}, and without the best coin: "
         f"{percent(coin)}", weeks > 0 and coin > 0),
        (f"t of at least {T_ALPHA:g} for what BTC and the alts as a group do not explain: {t_text(t_alpha, T_ALPHA)}",
         t_alpha >= T_ALPHA))
    conditions = [{"text": text, "ok": bool(ok)} for text, ok in tests]
    if all(one["ok"] for one in conditions):
        return "PASS", conditions
    return "FAIL" if net.mean() <= 0 or recent.mean() <= 0 else "NOT PROVEN", conditions


def decimals(value, passes, least=2):
    """How many decimals a figure is shown with: least, or as many as it takes for the rounded figure to pass or fail as the
    figure does. A t of 3.597 under a bar of 3.6 is not shown as 3.60."""
    return next((n for n in range(least, 12) if passes(round(value, n)) == passes(value)), 12)


def t_text(t, bar):
    return f"{t:.{decimals(t, lambda one: one >= bar)}f}"


def desk_book(verdicts):
    """The book §15 puts on the desk, from {book: verdict}: a PASS before a NOT PROVEN, three before funding, or None."""
    for wanted in ("PASS", "NOT PROVEN"):
        for book in JUDGED:
            if verdicts.get(book) == wanted:
                return book
    return None


def report(rows, coins):
    """§11's figures over the weeks in rows, which has the columns btc_week, alts_week and fifth_1..5 beside results()'s."""
    net, n = rows["net"], len(rows)
    low, high = interval(net)
    sd = float(net.std(ddof=1)) if n > 1 else float("nan")
    alpha, alpha_t, to_btc, to_alts = regress(net, rows["btc_week"], rows["alts_week"])
    by_alts, fifth = net.loc[rows["alts_week"].sort_values(kind="stable").index], max(1, round(n / 5))
    total, best = float(net.sum()), coins.sum().sort_values()
    percent = lambda value: float(value) * 100  # noqa: E731
    sizes = [(rows["before"] - rows[f"size_{i}"], rows[f"size_{i}"].mean()) for i in range(len(SIDES_USD))]
    return {
        "weeks": n, "first_week": f"{rows.index[0]:%Y-%m-%d}", "last_week": f"{rows.index[-1]:%Y-%m-%d}",
        "mean_pct": percent(net.mean()), "ci_pct": [percent(low), percent(high)], "t": float(nw_t(net)),
        "sd_pct": percent(sd),
        "sharpe": float(net.mean() / sd * math.sqrt(WEEKS_A_YEAR)) if sd > 0 else float("nan"),
        "worst_week_pct": percent(net.min()), "best_week_pct": percent(net.max()), "drawdown_pct": percent(drawdown(net)),
        "split_pct": {part: percent(rows[part].mean()) for part in PARTS},
        "trading_cost_pct": percent(rows["trading"].mean()),
        "alpha_pct": percent(alpha), "alpha_t": alpha_t, "beta_btc": to_btc, "beta_alts": to_alts,
        "best_fifth_of_alt_weeks_pct": percent(by_alts.iloc[-fifth:].mean()),
        "worst_fifth_of_alt_weeks_pct": percent(by_alts.iloc[:fifth].mean()),
        "turnover_pct": percent(rows["turnover"].mean()),
        "costs_doubled": {"mean_pct": percent((net - rows["trading"]).mean()), "t": float(nw_t(net - rows["trading"]))},
        # a share of a loss says nothing
        "top_five_coins_share": float(best.iloc[-5:].sum() / total) if total > 0 else None,
        "top_five_weeks_share": float(net.nlargest(5).sum() / total) if total > 0 else None,
        "fifths_pct": [percent(rows[f"fifth_{i}"].mean()) for i in range(1, 6)],
        "capacity": [{"side_usd": side, "mean_pct": percent(got.mean()), "t": float(nw_t(got)), "cost_pct": percent(cost)}
                     for side, (got, cost) in zip(SIDES_USD, sizes)]}


def spans(rows):
    """[(name, mask over rows)]: all weeks, each period and each year that has a week."""
    out = [("all", np.ones(len(rows), dtype=bool))]
    for name, first, last in PERIODS:
        out.append((name, ((rows.index >= first) if first else True) & ((rows.index <= last) if last else True)))
    out += [(str(year), rows.index.year == year) for year in sorted(set(rows.index.year))]
    return [(name, np.asarray(mask)) for name, mask in out if np.any(mask)]


def score(bars, weeks):
    """The study: {"books": {three, funding: verdict, conditions, report by span, weekly rows}, "singles": {calm, age}}."""
    counted = [at for at in weeks if at.counted]
    table = {at.t: scores(signals(bars, at), at) for at in counted}
    moves = pd.DataFrame({at.t: market(bars, at.t) for at in counted}, index=["btc_week", "alts_week"]).T
    out = {"books": {}, "singles": {}}
    for book in BOOKS:
        rows, coins = results(bars, weeks, chain(weeks, lambda at, book=book: table[at.t][book]))
        if not np.allclose(coins.sum(axis=1) + rows["hedge"], rows["net"], rtol=0, atol=1e-9):
            raise ArithmeticError("the coins and the hedge do not add up to the weekly result")
        if book not in JUDGED:
            net = rows["net"]
            out["singles"][book] = {"weeks": len(net), "mean_pct": float(net.mean()) * 100, "t": float(nw_t(net))}
            continue
        split = {at.t: fifths(bars, at, table[at.t][book]) for at in counted}
        rows = rows.join(moves).join(pd.DataFrame(split, index=[f"fifth_{i}" for i in range(1, 6)]).T)
        verdict, conditions = judge(rows["net"], rows["btc_week"], rows["alts_week"], coins.sum())
        out["books"][book] = {"verdict": verdict, "conditions": conditions,
                              "spans": {name: report(rows[mask], coins[mask]) for name, mask in spans(rows)}, "weekly": rows}
    return out


# ---------------------------------------------------------------- gates (§13)
def gate(name, ok, detail, figures):
    return {"name": name, "ok": None if ok is None else bool(ok), "detail": detail, "figures": figures}


def gate_data(bars, weeks, november, left_out=(), trading=()):
    """G0, on a store that check_panel_long has passed: ls_core.load raises otherwise.

    november  {symbol: closes of November 2026 in data/panel_xs, by day}
    left_out  the symbols the classes file leaves out by name; a contract missing for any other reason fails
    trading   the contracts that the long store has trading through the last exit. One of them that reads as settled, for
              want of bars in data/panel_xs after END, would pay the 5% for nothing
    """
    bad, counted, contracts = [], [at.t for at in weeks if at.counted], bars.close.shape[1]
    if len(counted) < MIN_WEEKS:
        bad.append(f"{len(counted)} Mondays have {ls.MIN_NAMES} eligible names, {MIN_WEEKS} are needed")
    unnamed = sorted(set(bars.left_out) - set(left_out))
    if unnamed:
        bad.append(f"{len(unnamed)} contracts are missing and not named in ls2_classes.json: {_some(unnamed)}")
    every = contracts + len(bars.left_out)
    if len(bars.left_out) > MAX_LEFT_OUT * every:
        bad.append(f"{len(bars.left_out)} of {every} contracts are left out, over {MAX_LEFT_OUT:.0%}")

    shared, apart, month = 0, 0, slice(*map(pd.Timestamp, OVERLAP))
    ours, lives = pd.concat([bars.close.loc[month], bars.btc_close.loc[month].rename("BTCUSDT")], axis=1), {}
    for name in ours.columns:
        lives.setdefault(name.split("__life")[0], []).append(name)
    for symbol, closes in november.items():
        if symbol in lives:
            ratio = closes / ours[lives[symbol]].bfill(axis=1).iloc[:, 0].reindex(closes.index)
            shared += int(ratio.notna().sum())
            apart += int(((ratio - 1).abs() > CLOSE_TOL).sum())
    if not shared or apart > (1 - CLOSE_SHARE) * shared:
        bad.append(f"{apart} of {shared} November closes are over {CLOSE_TOL:.2%} away from data/panel_xs")

    unfunded = {}
    for year in sorted({at.t.year for at in weeks}):
        seen = [(len(at.risk), len(at.names)) for at in weeks if at.t.year == year]
        tradeable, eligible = (sum(column) for column in zip(*seen))
        unfunded[str(year)] = round(1 - eligible / tradeable, 5) if tradeable else None
        if tradeable - eligible > MAX_UNFUNDED * tradeable:
            bad.append(f"missing funding removes {1 - eligible / tradeable:.1%} of the name-weeks of {year}, over "
                       f"{MAX_UNFUNDED:.0%}")

    btc = bars.btc_close[counted[0]:counted[-1] + 8 * DAY] if counted else bars.btc_close[:0]
    gone = btc.index[~(btc > 0)]
    if len(gone):
        bad.append(f"BTC has no close on {len(gone)} days, first {gone[0]:%Y-%m-%d}")
    cut = set()
    for at in weeks:
        if at.counted and at.t + 8 * DAY > pd.Timestamp(ls.END) and not len(gone):
            settled = _unit(bars, at, at.risk.index, charges=False)["settled"]
            cut |= set(settled.index[settled > 0]) & (set(trading) | set(bars.no_tail))
    if cut:
        bad.append(f"{len(cut)} contracts go on trading and read as settled, for want of bars in data/panel_xs after "
                   f"{ls.END}: {_some(sorted(cut))}")

    typical = pd.concat([at.risk["s"] for at in weeks]).groupby(level=0).median() if weeks else pd.Series(dtype=float)
    figures = {"mondays": len(weeks), "counted": len(counted), "contracts": contracts, "left_out": dict(bars.left_out),
               "skipped": [{"week": f"{at.t:%Y-%m-%d}", "eligible": len(at.names)} for at in weeks if not at.counted],
               "november": {"shared": shared, "apart": apart}, "unfunded_share": unfunded, "no_tail": list(bars.no_tail),
               "no_type_on_file": list(bars.unknown_class), "big_moves": [list(one) for one in bars.jumps],
               # for whoever keeps ls2_classes.json: what moves this little may be a stablecoin that is not on it
               "quiet": {name: round(float(s), 5) for name, s in typical[typical < QUIET].items()}}
    return gate("Data", not bad, "; ".join(bad) or (
        f"{len(counted)} of {len(weeks)} Mondays count, {contracts} contracts, {shared - apart} of {shared} November closes "
        f"agree, {len(bars.jumps)} one-day moves beyond {ls.JUMP:g} times kept"), figures)


def _some(names, show=8):
    return " ".join(list(names)[:show]) + (f" and {len(names) - show} more" if len(names) > show else "")


def gate_lookahead(bars, weeks, count=None):
    """G1: on random Mondays, every bar after t is replaced by noise and holes. Nothing decided at t may change."""
    counted = [at.t for at in weeks if at.counted]
    rng = np.random.default_rng([SEED, 1])
    picked = sorted(counted[i] for i in rng.choice(len(counted), min(count or LOOK_WEEKS, len(counted)), replace=False))
    changed = []
    for t in picked:
        one = _decided(bars, t)
        try:
            two = _decided(_scrambled(bars, t, rng), t)
        except (ValueError, KeyError):  # a decision that cannot be made any more has changed
            two = {}
        changed += [f"{t:%Y-%m-%d} {name}" for name in one if not _same(one[name], two.get(name))]
    detail = (f"{len(picked)} random Mondays: nothing decided at the close depends on a later bar" if not changed else
              f"{len(changed)} things change with later bars, first {_some(changed, 3)}")
    return gate("Look-ahead", picked and not changed, detail,
                {"mondays": [f"{t:%Y-%m-%d}" for t in picked], "changed": changed[:40]})


def _decided(bars, t):
    """Everything decided at Monday t, with the names held from the list of the Monday before."""
    weeks = [monday(bars, t - 7 * DAY), monday(bars, t)]
    out = {"eligibility": (list(weeks[1].risk.index), weeks[1].names), "risk": weeks[1].risk}
    if not weeks[1].counted:
        return out
    made = {at.t: signals(bars, at) for at in weeks if at.counted}
    table = {at.t: scores(made[at.t], at) for at in weeks if at.counted}
    out.update(signals=made[t], scores=table[t])
    for book in BOOKS:
        got = chain(weeks, lambda at, book=book: table[at.t][book])[t]
        out.update({f"picks of {book}": (got.longs, got.shorts), f"weights of {book}": got.w.to_frame(),
                    f"hedge of {book}": pd.DataFrame({"h": [got.h]})})
    return out


def _same(one, two):
    """Equal, for a frame up to rounding: the order of a sum may differ with where an array lies in memory."""
    if not isinstance(one, pd.DataFrame) or two is None:
        return one is not None and two is not None and one == two
    return (one.index.equals(two.index) and one.columns.equals(two.columns)
            and np.allclose(one.to_numpy(dtype=float), two.to_numpy(dtype=float), rtol=1e-9, atol=1e-14, equal_nan=True))


def _scrambled(bars, t, rng):
    """The bars with every value after t replaced by noise, a fifth of it missing."""
    late = bars.close.index > t

    def noise(old, draw):
        new = old.copy()
        values = draw(size=new.loc[late].shape)
        values[rng.random(values.shape) < 0.2] = np.nan
        new.loc[late] = values
        return new

    def price(size):
        return rng.lognormal(0, 3, size)

    def volume(size):
        return rng.lognormal(17, 3, size)

    def paid(size):
        return rng.normal(0, 0.01, size)
    return replace(bars, close=noise(bars.close, price), high=noise(bars.high, price), low=noise(bars.low, price),
                   volume_usd=noise(bars.volume_usd, volume), funding=noise(bars.funding, paid),
                   btc_close=noise(bars.btc_close, price), btc_funding=noise(bars.btc_funding, paid))


def placebo(bars, weeks, runs):
    """(before, after) trading costs: runs x counted weeks of results of random scores, the charges off.

    Each name has a random number that keeps PERSISTENCE of itself from week to week. It takes the place of a signal and
    goes through ranked, neutral and choose like one. The books' weeks are added up here by ls_core.week's linearity, which
    is what makes 2,000 runs affordable; the first run also goes through chain and results, and ArithmeticError is raised
    if the two ways differ.
    """
    rng, columns = np.random.default_rng([SEED, 2]), bars.close.columns
    where = {name: i for i, name in enumerate(columns)}
    state = rng.standard_normal((len(columns), runs))
    counted = [at for at in weeks if at.counted]
    before, cost = np.zeros((runs, len(counted))), np.zeros((runs, len(counted)))
    held, flat = [NOBODY] * runs, (np.zeros((runs, len(columns))), np.zeros(runs))
    first, number, last = {}, -1, None

    def trade(week, t, names, new, old):
        rate = ls.trade_cost(pd.Series(1.0, index=names), 1.0, pd.Series(dtype=float), 0.0,
                             ls.median_volume(bars, t, names)).to_numpy()
        at = [where[name] for name in names]
        cost[:, week] += np.abs(new[0][:, at] - old[0][:, at]) @ rate[:-1] + np.abs(new[1] - old[1]) * rate[-1]

    def left(at, book):
        """The books of Monday at as they stand at their exit close."""
        names = list(at.risk.index)
        w, h = ls.drifted(bars, at.t + 8 * DAY, at.t + DAY, pd.Series(1.0, index=names), 1.0)
        out = np.zeros_like(book[0])
        cols = [where[name] for name in names]
        out[:, cols] = book[0][:, cols] * w.to_numpy()
        return out, book[1] * h, names

    for at in weeks:
        state = PERSISTENCE * state + math.sqrt(1 - PERSISTENCE ** 2) * rng.standard_normal(state.shape)
        if not at.counted:
            continue
        number += 1
        u = ranked(pd.DataFrame(state[[where[name] for name in at.names]], index=at.names))
        table = neutral(u, at.risk.loc[at.names])
        first[at.t] = table[0].copy()  # a view would keep the week's whole table: 4 GB over the study
        values, index = table.to_numpy().T.copy(), table.index
        follows = last is not None and last[0].t == at.t - 7 * DAY
        w, h = np.zeros_like(flat[0]), np.zeros(runs)
        for run in range(runs):
            got = choose(pd.Series(values[run], index=index), at, held[run] if follows else NOBODY)
            held[run], h[run] = (got.longs, got.shorts), got.h
            w[run, [where[name] for name in got.longs + got.shorts]] = got.w.to_numpy()
        unit = _unit(bars, at, at.risk.index, charges=False)
        unit = (unit["price"] + unit["funding"]).to_numpy()
        before[:, number] = w[:, [where[name] for name in at.risk.index]] @ unit[:-1] + h * unit[-1]
        old = None if last is None else left(*last)
        names = list(at.risk.index)
        if follows:
            trade(number, at.t, names + [name for name in old[2] if name not in at.risk.index], (w, h), old)
        else:
            if old:
                trade(number - 1, last[0].t + 7 * DAY, old[2], flat, old)
            trade(number, at.t, names, (w, h), flat)
        last = (at, (w, h))
    if last is not None:
        old = left(*last)
        trade(number, last[0].t + 7 * DAY, old[2], flat, old)
    rows = results(bars, weeks, chain(weeks, lambda at: first[at.t]), charges=False).rows
    if not np.allclose(rows[["before", "trading"]].to_numpy().T, [before[0], cost[0]], rtol=0, atol=1e-9):
        raise ArithmeticError("the placebo's books and the study's do not earn the same from the same scores")
    return before, before - cost


def gate_placebo(bars, weeks, runs=None):
    """G2: random scores must earn nothing before costs, and their t must be spread as chance spreads it."""
    runs = runs or RUNS
    before, after = placebo(bars, weeks, runs)
    means = before.mean(axis=1) * 100
    error = float(means.std(ddof=1) / math.sqrt(runs))
    wide, high = float((np.abs(nw_t(before)) > T_WIDE).mean()), float((nw_t(after) >= T_ALL).mean())
    ok = abs(means.mean()) <= MEAN_SE * error and T_WIDE_SHARE[0] <= wide <= T_WIDE_SHARE[1] and high <= T_PASS_SHARE
    detail = (f"{runs:,} random rankings: mean {means.mean():+.4f}% a week before costs, {MEAN_SE:g} standard errors are "
              f"{MEAN_SE * error:.4f}%; |t| over {T_WIDE} in {wide:.1%}; t after costs of {T_ALL} or more in {high:.2%}")
    return gate("Placebo", ok, detail, {
        "runs": runs, "mean_before_pct": float(means.mean()), "standard_error_pct": error, "share_t_over_1.96": wide,
        "share_t_after_costs_over_bar": high, "mean_after_pct": float(after.mean()) * 100,
        "sd_of_a_week_pct": float(before.std(axis=1, ddof=1).mean()) * 100})


def gate_planted(bars, weeks):
    """G3: one point a name planted between entry and exit must show as two points a week, and nothing planted just before
    or just after may show.

    Scores are drawn fresh each week and no name is held over. With the hold band a name of this week's book is more likely
    to be in the next one, which really does own it on the day after this exit, so the planted day would show in a correct
    pipeline too. The books are picked once, on the bars as they are, and only their results are read from the planted bars.
    """
    rng = np.random.default_rng([SEED, 3])

    def draw(at):
        fresh = pd.DataFrame({"fresh": rng.standard_normal(len(at.names))}, index=at.names)
        return neutral(ranked(fresh), at.risk.loc[at.names])["fresh"]
    chosen = {t: book for t, book in chain(weeks, draw, hold=False).items() if book.w.clip(lower=0).sum() > 1 - 1e-9}
    at = {one.t: one for one in weeks}

    def mean(some):
        got = [ls.week(some, t, book.w, book.h, at[t].risk["beta"], charges=False) for t, book in chosen.items()]
        return float(np.mean([one["price"].sum() + one["funding"].sum() for one in got])) * 100 if got else float("nan")
    # Days after t, from close to close. The week's point is spread over its seven days, so a book entered a day late or left
    # a day early has six sevenths of it; one held a day before or after the week has the whole point planted there
    base, spans_of = mean(bars), {"held": (1, 8), "before": (0, 1), "after": (8, 9)}
    moved = {name: mean(planted(bars, chosen, *span)) - base for name, span in spans_of.items()}
    ok = all(abs(moved[name] - want) <= PLANT_TOL for name, want in (("held", 2), ("before", 0), ("after", 0)))
    detail = (f"one point a name, planted between entry and exit, moves the weekly mean by {moved['held']:+.3f} points; "
              f"planted before the entry by {moved['before']:+.3f}, after the exit by {moved['after']:+.3f}")
    return gate("Planted edge", ok, detail, {
        "weeks": len(chosen), **{f"{name}_points": value for name, value in moved.items()}})


def planted(bars, chosen, start, stop):
    """The bars with each long's return from the close of t+start to the close of t+stop one point higher and each short's one
    point lower, the point spread evenly over the days between: after j of n days the return since t+start has moved by j/n
    of it. Every later close keeps the whole, so no day outside changes. A close never goes below a hundredth of its own: a
    short that has lost nearly all cannot lose another point."""
    close = bars.close.where(ls.traded(bars)).ffill(limit=SPLIT_DAYS).to_numpy()
    step, index = np.ones(close.shape), bars.close.index
    share = np.arange(stop - start + 1)[:, None] / (stop - start)
    for t, book in chosen.items():
        a, b = index.get_loc(t) + start, index.get_loc(t) + stop
        if b >= len(index):
            continue
        at = bars.close.columns.get_indexer(book.w.index)
        more = 1 + np.sign(book.w.to_numpy()) * POINT * share * close[a, at] / close[a:b + 1, at]
        more = pd.DataFrame(more).ffill().fillna(1.0).clip(lower=0.01).to_numpy()
        step[a + 1:b + 1, at] *= more[1:] / more[:-1]
    return replace(bars, close=bars.close * np.cumprod(step, axis=0))


def gates(bars, weeks, november, left_out=(), trading=()):
    """The four gates in order. The other three are not run on data that failed the first."""
    out = [gate_data(bars, weeks, november, left_out, trading)]
    if not out[0]["ok"]:
        return out + [gate(name, None, "not run: the data gate failed", {}) for name in
                      ("Look-ahead", "Placebo", "Planted edge")]
    return out + [gate_lookahead(bars, weeks), gate_placebo(bars, weeks), gate_planted(bars, weeks)]
