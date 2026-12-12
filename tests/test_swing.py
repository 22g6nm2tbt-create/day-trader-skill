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
