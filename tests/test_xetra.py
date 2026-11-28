"""Xetra (Frankfurt) market switch: clock, calendar, tickers. Offline."""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _load import load  # noqa: E402

SCRIPTS = (("trader-scanner", "scan"), ("trader-entry", "entry"),
           ("trader-exit", "exit"), ("trader-timemachine", "timemachine"))
U = datetime.datetime


class XetraBase(unittest.TestCase):
    def setUp(self):
        self._out, self._err = sys.stdout, sys.stderr
        self._env = os.environ.pop("TRADER_MARKET", None)

    def tearDown(self):
        sys.stdout, sys.stderr = self._out, self._err
        if self._env is not None:
            os.environ["TRADER_MARKET"] = self._env


class TestClock(XetraBase):
    def test_frankfurt_offset_edges(self):
        m = load("trader-scanner", "scan")
        # 2026: summer time from 29 March 01:00 UTC to 25 October 01:00 UTC
        self.assertEqual(m.frankfurt_offset(U(2026, 3, 29, 0, 59)), 1)
        self.assertEqual(m.frankfurt_offset(U(2026, 3, 29, 1, 0)), 2)
        self.assertEqual(m.frankfurt_offset(U(2026, 10, 25, 0, 59)), 2)
        self.assertEqual(m.frankfurt_offset(U(2026, 10, 25, 1, 0)), 1)
        self.assertEqual(m.frankfurt_offset(U(2027, 3, 28, 1, 0)), 2)

    def test_local_round_trip(self):
        m = load("trader-scanner", "scan")
        m.use_market("xetra")
        self.assertEqual(m.eastern_to_utc(U(2026, 11, 27, 9, 0)), U(2026, 11, 27, 8, 0))
        self.assertEqual(m.eastern_to_utc(U(2026, 7, 1, 9, 0)), U(2026, 7, 1, 7, 0))
        self.assertEqual(m.to_eastern(U(2026, 7, 1, 7, 0)), U(2026, 7, 1, 9, 0))


class TestCalendar(XetraBase):
    def test_session_and_holidays(self):
        for folder, name in (("trader-scanner", "scan"), ("trader-entry", "entry"), ("trader-exit", "exit")):
            m = load(folder, name)
            m.use_market("xetra")
            self.assertEqual(m.session(datetime.date(2026, 11, 27)),
                             (datetime.time(9, 0), datetime.time(17, 30)), name)
            self.assertIsNone(m.session(datetime.date(2026, 12, 24)), name)   # Heiligabend
            self.assertIsNone(m.session(datetime.date(2026, 4, 6)), name)     # Ostermontag
            self.assertIsNotNone(m.session(datetime.date(2026, 11, 26)), name)  # Thanksgiving: Xetra trades

    def test_defaults(self):
        e = load("trader-entry", "entry")
        e.use_market("xetra")
        self.assertEqual(e.DEFAULTS["no_entries_after"], "17:00")
        x = load("trader-exit", "exit")
        x.use_market("xetra")
        self.assertEqual(x.DEFAULTS["flat_by"], "17:25")
        t = load("trader-timemachine", "timemachine")
        t.use_market("xetra")
        self.assertEqual((t.SESSION_BARS, t.OPEN_MIN, t.CLOSE_MIN), (102, 540, 1050))

    def test_us_untouched_without_switch(self):
        m = load("trader-scanner", "scan")
        self.assertEqual(m.market_argv(["daily", "--symbols", "TSLA"]), ["daily", "--symbols", "TSLA"])
        self.assertEqual(m.MARKET, "us")
        self.assertEqual(m.OPEN, datetime.time(9, 30))


class TestSwitch(XetraBase):
    def test_flag_env_and_ticker(self):
        m = load("trader-entry", "entry")
        self.assertEqual(m.market_argv(["check", "SAP", "--market", "xetra"]), ["check", "SAP"])
        self.assertEqual(m.MARKET, "xetra")
        m = load("trader-entry", "entry")
        m.market_argv(["check", "sap.de"])
        self.assertEqual(m.MARKET, "xetra")
        os.environ["TRADER_MARKET"] = "xetra"
        m = load("trader-timemachine", "timemachine")
        m.market_argv(["run"])
        self.assertEqual(m.MARKET, "xetra")

    def test_yahoo_symbols(self):
        for folder, name in SCRIPTS:
            m = load(folder, name)
            self.assertEqual(m.yahoo_symbol("BRK.B"), "BRK-B", name)
            self.assertEqual(m.yahoo_symbol("SAP.DE"), "SAP.DE", name)
            self.assertEqual(m.yahoo_symbol("1cov.de"), "1COV.DE", name)

    def test_relabel(self):
        m = load("trader-scanner", "scan")

        class Sink(object):
            text = ""

            def write(self, t):
                Sink.text += t
        r = m._Relabel(Sink())
        r.write("10:15 AM ET, New York, NYSE holiday, $44.21, ETF")
        self.assertEqual(Sink.text, "10:15 AM Frankfurt, Frankfurt, Xetra holiday, €44.21, ETF")

    def test_universe(self):
        m = load("trader-scanner", "scan")
        syms = [s for s, _ in m.XETRA_UNIVERSE]
        self.assertGreaterEqual(len(syms), 150)
        self.assertEqual(len(syms), len(set(syms)))
        self.assertTrue(all(s.endswith(".DE") for s in syms))
        for s in ("SAP.DE", "SIE.DE", "ALV.DE", "RHM.DE"):
            self.assertIn(s, syms)


if __name__ == "__main__":
    unittest.main()
