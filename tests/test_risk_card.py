"""The risk card is one computation for one as_of (2026-12-17 review of the published risk key).

The hosted card was put together from three scripts run on different days: inputs of 2026-11-20, analogs and a
paper track of 2026-11-21, and the daily state and dial, with a vol scalar of 1.0 the dial had not used (it used
0.7147) and a paper track whose start followed the key's as_of, so it restarted every day. Here every dated part
equals the card's as_of, a stale or missing source is unavailable and says so, the inputs no builder computes are
listed with the reason, the paper track keeps its start (from the key, or from the newest recorded card when the
key has none), a card that disagrees with itself is not written, and score_r1 no longer overwrites the key.
Every test writes to a temporary directory; nothing calls the network or write_result.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from regime_tester import risk_card  # noqa: E402
from regime_tester.risk import dial_of  # noqa: E402

PUBLISHED = [  # the names and order of the inputs list published on 2026-12-17 (score_r1.py SECTION_1)
    "btc_vs_200d", "weekly_band", "sma50_vs_200d", "alt_vs_200d", "alt_vs_50d", "eth_btc_30d", "alt_vs_btc_30d",
    "rv_30", "rv_pct", "dvol", "dvol_minus_rv", "funding", "funding_pct", "oi_vs_90d_high", "oi_change_30d",
    "oi_flush", "liq_cascade", "basis_pct", "breadth_above_50d", "breadth_above_200d", "funding_crowded_share",
    "stablecoin_supply_30d", "etf_flows_20d", "exchange_balance", "dxy_30d", "us10y_30d", "btc_ndx_corr_60d",
    "drawdown_90d", "drawdown_ath", "drawdown_alt_90d", "book_drawdown", "heat",
]
FIELDS = ["name", "value", "pct", "flag", "effect", "available", "as_of", "stale", "reason"]


def panel_and_market(days=600, end="2026-12-16", funding_end="2026-11-28", seed=5):
    rng = np.random.default_rng(seed)
    index = pd.date_range(end=end, periods=days, freq="D", tz="UTC")
    close = pd.Series(90_000 * np.exp(np.cumsum(-0.001 + rng.normal(0, 0.05, days))), index=index)
    alt = pd.Series(np.exp(np.cumsum(-0.002 + rng.normal(0, 0.06, days))), index=index)
    panel = pd.DataFrame({"btc_price": close, "eth_price": close * 0.03, "alt_price": alt,
                          "btc_funding": 0.0001, "basis_btc": rng.normal(5, 1, days)}, index=index)
    panel.loc[panel.index > pd.Timestamp(funding_end, tz="UTC"), "basis_btc"] = np.nan  # no puller since
    market = pd.DataFrame({"dvol_level_btc": rng.normal(60, 5, days),
                           "funding_oiw_btc": rng.normal(0.002, 0.001, days)}, index=index)
    market.loc[market.index > pd.Timestamp(funding_end, tz="UTC"), "funding_oiw_btc"] = np.nan
    return panel, market


class OneComputation(unittest.TestCase):
    def setUp(self):
        self.panel, self.market = panel_and_market()
        self.card, self.walked = risk_card.build_card(self.panel, self.market)
        self.inputs = {item["name"]: item for item in self.card["inputs"]}

    def test_every_part_is_for_the_card_s_as_of_and_the_check_passes(self):
        card = self.card
        self.assertEqual(card["as_of"], "2026-12-16")
        self.assertEqual(risk_card.check_card(card), [])
        self.assertEqual(card["series"]["date"][-1], card["as_of"])
        self.assertEqual(len(card["series"]["date"]), 365)
        self.assertEqual(card["series"]["state"][-1], card["state"])
        self.assertEqual(card["series"]["dial"][-1], card["dial"])
        self.assertEqual(card["paper"]["through"], card["as_of"])
        for item in card["inputs"]:
            if item["available"]:
                self.assertEqual(item["as_of"], card["as_of"], item["name"])
        self.assertTrue(all(row["date"] < card["as_of"] for row in card["analogs"]))
        json.dumps(card, allow_nan=False)

    def test_the_vol_scalar_is_the_one_the_dial_used(self):
        card, last = self.card, self.walked.iloc[-1]
        self.assertEqual(card["vol_scalar"], float(last["vol_scalar"]))
        self.assertLess(card["vol_scalar"], 1.0)  # about 95 percent realized vol against the 60 percent target
        self.assertEqual(card["dial"], dial_of(card["state"], card["vol_scalar"]))
        self.assertEqual(self.inputs["rv_30"]["value"], float(last["rv_30"]))

    def test_inputs_keep_the_published_names_order_and_fields(self):
        names = [item["name"] for item in self.card["inputs"]]
        self.assertEqual(names[:len(PUBLISHED)], PUBLISHED)
        self.assertEqual(names[len(PUBLISHED):], ["alt_drop_cut", "vol_expanding"])
        for item in self.card["inputs"]:
            self.assertEqual(list(item), FIELDS)

    def test_the_inputs_score_r1_could_not_compute_are_computed(self):
        # score_r1.enrich looked for alt_price in the readings frame, which never has it
        self.assertTrue(self.inputs["alt_vs_btc_30d"]["available"])
        self.assertTrue(self.inputs["dvol_minus_rv"]["available"])
        self.assertTrue(self.inputs["dvol"]["available"])

    def test_a_stale_source_is_unavailable_dated_and_named_in_the_note(self):
        for name in ("funding", "funding_pct", "basis_pct"):
            item = self.inputs[name]
            self.assertFalse(item["available"], name)
            self.assertIsNone(item["value"], name)  # the 2026-11-28 value is not carried to 2026-12-16
            self.assertEqual((item["as_of"], item["stale"]), ("2026-11-28", True), name)
            self.assertIn("the source ends 2026-11-28", item["reason"])
        note = self.card["note"]
        self.assertIn("Laevitas OI-weighted funding (data/raw/oiw_funding_btc*.json) ends 2026-11-28", note)
        self.assertIn("Laevitas basis (data/panel.csv basis_btc) ends 2026-11-28", note)

    def test_a_source_a_day_or_two_behind_is_unavailable_but_not_stale(self):
        market = self.market.copy()
        market.loc[market.index[-2:], "dvol_level_btc"] = np.nan
        card, _ = risk_card.build_card(self.panel, market)
        dvol = {item["name"]: item for item in card["inputs"]}["dvol"]
        self.assertEqual((dvol["available"], dvol["as_of"], dvol["stale"]), (False, "2026-12-14", False))
        self.assertIn("No reading on 2026-12-16: dvol and dvol_minus_rv.", card["note"])
        self.assertEqual(risk_card.check_card(card), [])

    def test_a_missing_source_is_unavailable_and_stale(self):
        card, _ = risk_card.build_card(self.panel, pd.DataFrame())
        dvol = {item["name"]: item for item in card["inputs"]}["dvol"]
        self.assertEqual((dvol["available"], dvol["as_of"], dvol["stale"]), (False, None, True))
        self.assertIn("source missing: Laevitas DVOL", dvol["reason"])
        self.assertIn("Laevitas DVOL (data/raw/dvol_btc*.json) is missing", card["note"])
        self.assertEqual(risk_card.check_card(card), [])

    def test_inputs_the_state_rules_do_not_read_are_listed_not_computed(self):
        for name in ("breadth_above_50d", "breadth_above_200d", "oi_flush", "liq_cascade", "alt_drop_cut",
                     "vol_expanding"):
            item = self.inputs[name]
            self.assertFalse(item["available"], name)
            self.assertTrue(item["reason"].startswith(("not computed", "not applied")), name)
            self.assertIn("needs the owner", item["reason"])
            self.assertIn(name, self.card["note"])
        self.assertFalse(self.card["emergency_cut"])


class CheckCard(unittest.TestCase):
    def setUp(self):
        panel, market = panel_and_market()
        self.card, _ = risk_card.build_card(panel, market)

    def broken(self, change):
        card = json.loads(json.dumps(self.card))
        change(card)
        return risk_card.check_card(card)

    def test_a_part_for_another_day_is_refused(self):
        def old_series(card):
            card["series"]["date"][-1] = "2026-12-15"
        self.assertEqual(self.broken(old_series), ["series is for 2026-12-15, the card for 2026-12-16"])

        def old_input(card):
            card["inputs"][0]["as_of"] = "2026-11-20"  # the 2026-11-20 inputs under a 2026-12-16 state
        self.assertIn("input btc_vs_200d is for 2026-11-20, the card for 2026-12-16", self.broken(old_input))

    def test_a_vol_scalar_the_dial_did_not_use_is_refused(self):
        def published_scalar(card):
            card["vol_scalar"] = 1.0
        problems = self.broken(published_scalar)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith(f"dial {self.card['dial']} is not"), problems)

    def test_the_cut_is_a_third_off_the_state_s_dial(self):
        def cut(card):
            card["emergency_cut"] = True
        self.assertEqual(len(self.broken(cut)), 1)

        def cut_applied(card):
            card["emergency_cut"] = True
            card["dial"] = round(dial_of(card["state"], card["vol_scalar"]) * 2 / 3, 4)
        self.assertEqual(self.broken(cut_applied), [])

    def test_a_wrong_stale_flag_is_refused(self):
        def fresh(card):
            next(i for i in card["inputs"] if i["name"] == "funding")["stale"] = False
        self.assertEqual(self.broken(fresh), ["input funding dated 2026-11-28 has stale False"])


class PaperTrack(unittest.TestCase):
    def test_the_start_is_kept_from_the_key_and_never_moves(self):
        panel, market = panel_and_market()
        first, _ = risk_card.build_card(panel.iloc[:-5], market)
        self.assertEqual(first["paper"], {"since": "2026-12-11", "return": 0.0, "hold_return": 0.0,
                                          "through": "2026-12-11"})
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, "risk.json")
            with open(key, "w") as fh:
                json.dump(first, fh)
            since = risk_card.prior_since(key, tmp)
        later, walked = risk_card.build_card(panel, market, since)
        self.assertEqual(later["paper"]["since"], "2026-12-11")  # was the new as_of, 2026-12-16
        self.assertEqual(later["paper"]["through"], "2026-12-16")
        prices = risk_card.blend(panel)
        day = lambda d: pd.Timestamp(d, tz="UTC")  # noqa: E731
        hold = prices.loc[day("2026-12-16")] / prices.loc[day("2026-12-11")] - 1
        self.assertAlmostEqual(later["paper"]["hold_return"], round(float(hold), 4))
        self.assertNotEqual(later["paper"]["return"], 0.0)

    def test_a_key_without_a_start_or_with_a_bad_one_gives_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, "risk.json")
            self.assertIsNone(risk_card.prior_since(key, tmp))
            for body in ('{"as_of": "2026-12-15"}', '{"paper": {"since": null}}', '{"paper": {"since": "soon"}}',
                         "not json", "[]"):
                with open(key, "w") as fh:
                    fh.write(body)
                self.assertIsNone(risk_card.prior_since(key, tmp), body)

    def test_a_key_without_a_start_takes_it_from_the_newest_recorded_card(self):
        # score_r1 used to overwrite the key with {as_of, inputs, note}; the next card then restarted the track
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, "risk.json")
            results = os.path.join(tmp, "results")
            os.makedirs(results)
            with open(key, "w") as fh:
                json.dump({"as_of": "2026-12-16", "inputs": [], "note": "R1 readings."}, fh)
            for day, body in (("2026-12-15", {"paper": {"since": "2026-11-20"}}),
                              ("2026-12-16", {"paper": {"since": "2026-11-21"}}),
                              ("2026-12-17", {"paper": {"since": None}})):  # newest, but no start: skipped
                with open(os.path.join(results, f"{day}_risk_daily.json"), "w") as fh:
                    json.dump(body, fh)
            with open(os.path.join(results, "2026-12-18_r2_state.json"), "w") as fh:  # another record: not read
                json.dump({"paper": {"since": "2026-12-01"}}, fh)
            self.assertEqual(risk_card.prior_since(key, results), "2026-11-21")
            self.assertIsNone(risk_card.prior_since(key, None))
            with open(key, "w") as fh:  # the key's own start wins over any record
                json.dump({"paper": {"since": "2026-11-19"}}, fh)
            self.assertEqual(risk_card.prior_since(key, results), "2026-11-19")


class Writers(unittest.TestCase):
    """build_risk.refresh() writes the whole key; score_r2 and score_r5 call the same build and write no key."""

    def setUp(self):
        import build_risk
        import score_r2
        import score_r5
        self.build_risk, self.score_r2, self.score_r5 = build_risk, score_r2, score_r5
        self.tmp = tempfile.TemporaryDirectory()
        self.panel_path = os.path.join(self.tmp.name, "panel.csv")
        self.key = os.path.join(self.tmp.name, "keys", "risk.json")
        self.results = os.path.join(self.tmp.name, "results")  # the box's results/ holds real risk_daily records
        self.panel, self.market = panel_and_market()
        self.write_panel(self.panel.iloc[:-1])
        self.patches = [mock.patch.object(build_risk, "PANEL", self.panel_path),
                        mock.patch.object(build_risk, "KEY", self.key),
                        mock.patch.object(build_risk, "RESULTS", self.results),
                        mock.patch.object(build_risk, "market_measures", lambda: self.market),
                        mock.patch.object(score_r5, "PANEL", self.panel_path),
                        mock.patch.object(score_r5, "KEY", self.key),
                        mock.patch.object(score_r5, "RESULTS", self.results),
                        mock.patch.object(score_r5, "market_measures", lambda: self.market)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def write_panel(self, panel):
        panel.to_csv(self.panel_path)

    def refresh(self):
        with redirect_stdout(io.StringIO()):
            return self.build_risk.refresh()

    def test_the_key_is_written_whole_and_the_paper_start_survives_the_next_day(self):
        card, facts = self.refresh()
        with open(self.key) as fh:
            written = json.load(fh)
        self.assertEqual(written, json.loads(json.dumps(card)))
        self.assertEqual((written["as_of"], written["paper"]["since"]), ("2026-12-15", "2026-12-15"))
        self.assertEqual(facts, {"panel_rows": 599, "paper_since_kept": False})
        self.write_panel(self.panel)
        card, facts = self.refresh()
        self.assertEqual((card["as_of"], card["paper"]["since"], facts["paper_since_kept"]),
                         ("2026-12-16", "2026-12-15", True))

    def test_a_key_overwritten_without_a_start_keeps_the_recorded_start(self):
        card, _ = self.refresh()
        os.makedirs(self.results)
        with open(os.path.join(self.results, "2026-12-16_risk_daily.json"), "w") as fh:  # as main() records it
            json.dump(card, fh)
        with open(self.key, "w") as fh:  # what a hand run of score_r1 used to leave
            json.dump({"as_of": "2026-12-15", "inputs": card["inputs"], "note": "R1 readings."}, fh)
        self.write_panel(self.panel)
        card, facts = self.refresh()
        self.assertEqual((card["as_of"], card["paper"]["since"], facts["paper_since_kept"]),
                         ("2026-12-16", "2026-12-15", True))

    def test_score_r1_writes_no_key(self):
        # it overwrote the whole key with {as_of, inputs, note}: no state, no dial, no paper track
        import importlib
        import dashboard_io
        import score_r1
        try:
            with mock.patch.object(dashboard_io, "write_key") as write_key:
                importlib.reload(score_r1)  # binds the mock if the script imports write_key
                with mock.patch.object(score_r1, "PANEL", self.panel_path), \
                        mock.patch.object(score_r1, "market_measures", lambda: self.market), \
                        mock.patch.object(score_r1, "write_result", return_value="r1.json") as recorded, \
                        redirect_stdout(io.StringIO()):
                    score_r1.main()
        finally:
            importlib.reload(score_r1)
        write_key.assert_not_called()
        self.assertFalse(os.path.exists(self.key))
        self.assertEqual(recorded.call_args.args[0], "r1_inputs")
        self.assertEqual(recorded.call_args.args[1]["as_of"], "2026-12-15")

    def test_a_card_that_disagrees_is_refused_and_nothing_is_written(self):
        os.makedirs(os.path.dirname(self.key))
        with open(self.key, "w") as fh:
            fh.write('{"as_of": "2026-12-14"}')
        with mock.patch.object(risk_card, "check_card", return_value=["series is for 2026-12-14"]), \
                redirect_stdout(io.StringIO()) as printed, self.assertRaises(SystemExit) as stop:
            self.build_risk.refresh()
        self.assertEqual(stop.exception.code, 3)
        self.assertTrue(printed.getvalue().strip().splitlines()[-1].startswith("RISK-CARD-REFUSED as_of 2026-12-15"))
        with open(self.key) as fh:
            self.assertEqual(fh.read(), '{"as_of": "2026-12-14"}')

    def test_score_r2_is_the_same_card_with_its_payload_keys(self):
        seen = {}

        def fake_write_result(name, payload, inputs):
            seen.update(name=name, payload=payload, inputs=inputs)
            return os.path.join(self.tmp.name, "r2.json")
        with mock.patch.object(self.score_r2, "write_result", side_effect=fake_write_result), \
                redirect_stdout(io.StringIO()):
            self.score_r2.main()
        with open(self.key) as fh:
            key = json.load(fh)
        payload = seen["payload"]
        self.assertEqual(seen["name"], "r2_state")
        self.assertEqual(sorted(payload), sorted([
            "item", "as_of", "scheduler_slot", "state", "dial", "days_in_state", "changed_on", "rules_fired",
            "vol_scalar", "emergency_cut", "panel_rows", "breadth_used"]))
        self.assertTrue(payload["scheduler_slot"])
        for field in ("as_of", "state", "dial", "days_in_state", "changed_on", "rules_fired", "vol_scalar"):
            self.assertEqual(payload[field], key[field], field)
        self.assertEqual(seen["inputs"][0], "data/panel.csv")

    def test_score_r5_keeps_the_start_and_writes_no_key(self):
        self.refresh()
        with open(self.key) as fh:
            before = fh.read()
        self.write_panel(self.panel)
        seen = {}
        with mock.patch.object(self.score_r5, "write_result",
                               side_effect=lambda name, payload, inputs: seen.update(payload=payload) or "r5.json"), \
                redirect_stdout(io.StringIO()):
            self.score_r5.main()
        paper = seen["payload"]["paper"]
        self.assertEqual((seen["payload"]["as_of"], paper["since"], paper["through"]),
                         ("2026-12-16", "2026-12-15", "2026-12-16"))
        self.assertEqual(seen["payload"]["analog_count"], 10)
        with open(self.key) as fh:
            self.assertEqual(fh.read(), before)


if __name__ == "__main__":
    unittest.main()
