import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("swing", os.path.join(ROOT, "trader-timemachine", "swing.py"))
swing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swing)


def bar(d, o, h, l, c):
    return [d, o, h, l, c, 1000]


class SwingTest(unittest.TestCase):
    def test_adjust_applies_factor(self):
        rows = swing.adjust([{"date": "2024-01-02", "open": 10, "high": 12, "low": 9, "close": 10,
                              "adjusted_close": 5, "volume": 100}])
        self.assertEqual(rows, [["2024-01-02", 5.0, 6.0, 4.5, 5, 200.0]])

    def test_target_hit(self):
        rows = [bar("d0", 100, 101, 99, 100), bar("d1", 100, 106, 99, 105)]
        self.assertEqual(swing.simulate(rows, 0, 95, 105, None, 20), (105, "target", 2))

    def test_gap_through_stop_fills_at_open(self):
        rows = [bar("d0", 100, 101, 99, 100), bar("d1", 90, 92, 89, 91)]
        self.assertEqual(swing.simulate(rows, 0, 95, 110, None, 20), (90, "stop", 2))

    def test_both_touched_counts_as_stop(self):
        rows = [bar("d0", 100, 111, 94, 100)]
        self.assertEqual(swing.simulate(rows, 0, 95, 110, None, 20)[1], "stop")

    def test_time_exit(self):
        rows = [bar("d%d" % i, 100, 101, 99, 100 + i) for i in range(8)]
        self.assertEqual(swing.simulate(rows, 0, 90, None, 5, 20), (104, "time", 5))


if __name__ == "__main__":
    unittest.main()


class PaperTest(unittest.TestCase):
    def rows(self, tail):
        # 40 calm days, then a slide that pushes RSI under 30, then `tail`
        r = [["2024-01-%02d" % (i + 1) if i < 31 else "2024-02-%02d" % (i - 30), 100, 101, 99, 100, 1e6]
             for i in range(40)]
        px = 100.0
        for k in range(10):
            px -= 2
            r.append(["2024-03-%02d" % (k + 1), px + 1, px + 1.5, px - 0.5, px, 1e6])
        for k, (o, h, l, c) in enumerate(tail):
            r.append(["2024-04-%02d" % (k + 1), o, h, l, c, 1e6])
        return r

    def test_pending_signal_on_last_close(self):
        ts = swing.paper_symbol(self.rows([]), "2024-03-10", "2024-03-10")
        self.assertEqual([t["status"] for t in ts], ["pending"])

    def test_signal_fills_next_open_and_stays_open(self):
        ts = swing.paper_symbol(self.rows([(80, 81, 79.5, 80.5)]), "2024-03-10", "2024-03-10")
        self.assertEqual(ts[0]["status"], "open")
        self.assertEqual(ts[0]["entry"], 80)
        self.assertEqual(ts[0]["entry_date"], "2024-04-01")
