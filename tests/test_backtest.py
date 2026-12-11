"""Xetra ORB backtest: the rule on synthetic sessions, the run end to end. Offline."""

import datetime
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _load import load  # noqa: E402

bt = load("trader-timemachine", "backtest")


def flat_day(p=100.0):
    return [(p, p + 0.1, p - 0.1, p, 1000.0) for _ in range(bt.BARS)]


def utc_ts(day, k, summer=False):
    """bar k of a Frankfurt session -> unix seconds."""
    local = datetime.datetime.combine(day, datetime.time(9, 0)) + datetime.timedelta(minutes=5 * k)
    utc = local - datetime.timedelta(hours=2 if summer else 1)
    return int((utc - bt.EPOCH).total_seconds())


class TestRule(unittest.TestCase):
    def test_no_breakout_no_trade(self):
        self.assertIsNone(bt.trade(flat_day(), 3, "or-mid", 2.0))

    def test_target_hit(self):
        b = flat_day()
        b[3] = (100.0, 100.3, 100.0, 100.2, 1.0)     # closes above the range high 100.1
        b[4] = (100.2, 100.3, 100.15, 100.25, 1.0)  # stays above the stop
        b[5] = (100.2, 100.5, 100.2, 100.4, 1.0)     # stop 100.00, risk 0.2, 1R target 100.4
        t = bt.trade(b, 3, "or-mid", 1.0)
        self.assertEqual(t["out"], "target")
        self.assertAlmostEqual(t["r"], 1.0, places=6)

    def test_stop_wins_a_two_sided_bar(self):
        b = flat_day()
        b[3] = (100.0, 100.3, 100.0, 100.2, 1.0)
        b[4] = (100.2, 101.0, 99.0, 100.2, 1.0)      # touches stop and target
        t = bt.trade(b, 3, "or-mid", 1.0)
        self.assertEqual(t["out"], "stop")
        self.assertAlmostEqual(t["r"], -1.0, places=6)

    def test_flat_by_close(self):
        b = flat_day()
        b[3] = (100.0, 100.3, 100.05, 100.2, 1.0)
        for j in range(4, bt.BARS):
            b[j] = (100.2, 100.25, 100.15, 100.2, 1.0)
        b[bt.FLAT_BAR] = (100.2, 100.25, 100.15, 100.25, 1.0)
        t = bt.trade(b, 3, "or-low", 2.0)           # stop 99.90, risk 0.30
        self.assertEqual(t["out"], "close")
        self.assertAlmostEqual(t["r"], (100.25 - 100.2) / 0.3, places=6)

    def test_no_entry_after_17(self):
        b = flat_day()
        b[96] = (100.0, 100.3, 100.0, 100.2, 1.0)    # bar 96 closes 17:05
        self.assertIsNone(bt.trade(b, 3, "or-mid", 2.0))

    def test_sessions_drop_auction_and_need_grid(self):
        d = datetime.date(2026, 12, 9)
        rows = [[utc_ts(d, k), 1, 2, 0.5, 1.5, 10] for k in range(bt.BARS + 1)]  # + the 17:30 auction
        days = bt.sessions(rows)
        self.assertEqual(len(days[d]), bt.BARS)
        self.assertTrue(all(b is not None for b in days[d]))
        s = datetime.date(2026, 7, 8)                  # summer time
        days = bt.sessions([[utc_ts(s, 0, summer=True), 1, 2, 0.5, 1.5, 10]])
        self.assertIsNotNone(days[s][0])

    def test_eodhd_symbol(self):
        self.assertEqual(bt.eodhd_symbol("SAP.DE"), "SAP.XETRA")


class TestRun(unittest.TestCase):
    def test_run_end_to_end(self):
        tmp = tempfile.mkdtemp()
        try:
            data = os.path.join(tmp, "data")
            os.makedirs(data)
            rows = []
            d = datetime.date(2024, 1, 2)
            for n in range(40):
                while d.weekday() >= 5:
                    d += datetime.timedelta(days=1)
                for k, (o, h, l, c, v) in enumerate(flat_day()):
                    if k == 3:
                        o, h, l, c = 100.0, 100.3, 100.0, 100.2
                    if k == 4:
                        o, h, l, c = 100.2, 100.3, 100.15, 100.25
                    if k == 5:
                        o, h, l, c = 100.2, 100.5, 100.2, 100.4
                    rows.append([utc_ts(d, k), o, h, l, c, v])
                d += datetime.timedelta(days=1)
            with gzip.open(os.path.join(data, "TEST.DE.json.gz"), "wt") as fh:
                json.dump(rows, fh)
            out = os.path.join(tmp, "out")
            self.assertEqual(bt.main(["run", "--data", data, "--out", out, "--split", "2024-02-01",
                                      "--cost-bps", "0"]), 0)
            res = json.load(open(os.path.join(out, "results.json")))
            v = res["variants"]["or-mid 1R"]
            self.assertEqual(v["tune"]["trades"] + v["check"]["trades"], 40)
            self.assertAlmostEqual(v["tune"]["avg_r"], 1.0, places=6)
            self.assertIn("or-mid 1R + history filter", res["variants"])
            self.assertTrue(os.path.exists(os.path.join(out, "report.md")))
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
