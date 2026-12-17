import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from momentum import MIN, Config, Divergence, Engine, Level, Unit, nested
from replay_momentum import DATA, load


def stamp(date):
    return int(datetime.fromisoformat(date + "+00:00").timestamp() * 1000)


class MomentumTests(unittest.TestCase):
    def setUp(self):
        self.x = Level(Config(widening=0), 1, MIN)
        self.x.tr = 4  # width=1
        self.x.amplitude = 1
        self.t = 0

    def bar(self, dif, dea, price=10):
        x = self.x
        x.dif, x.dea = dif, dea
        x.delta = dif - dea - x.hist
        x.hist = dif - dea
        x.observe(self.t, price, price - 1, self.t + MIN)
        self.t += MIN
        x.update_candidate(self.t)

    def test_return_near_light_and_weak_cross(self):
        self.bar(4, 3)
        for value in (0.4, -0.4, -1.3, -1.4):
            self.bar(value - 0.1, value)
            self.assertEqual(self.x.zone, 1)
            self.assertEqual(self.x.returns, 1)
        self.bar(-4, -1.6)
        self.assertEqual(self.x.seg, -1)
        self.assertEqual(self.x.returns, 0)
        self.assertEqual(self.x.zone, 0)

    def test_cross_retains_previous_expansion(self):
        self.bar(4, 3)
        self.bar(-2, -0.4)
        self.assertEqual(self.x.zone, 1)
        self.bar(-1.3, -1.2)
        self.assertEqual(self.x.seg, -1)

    def test_gaps_v_and_promotion_are_separate(self):
        for d in (4, 3, 3.8, 5, 4):
            self.bar(d, 3)
        self.assertEqual(self.x.gaps, 0)
        for d in (2, 4, 2, 4):
            self.bar(d, 3)
        self.assertEqual(self.x.gaps, 2)
        self.bar(0.2, 0.8)
        self.assertEqual(self.x.possible, -1)
        self.assertEqual(self.x.returns, 1)
        self.assertEqual(self.x.v_side, 0)
        self.bar(4, 3)
        self.bar(0.3, 0.4)
        self.assertEqual(self.x.returns, 2)
        self.x.hist, self.x.delta = -2, -1
        self.x.turn(2, -1, self.t)
        self.assertEqual(self.x.v_side, -1)
        self.x.turn(-1, 1, self.t + MIN)
        self.assertEqual(self.x.v_side, 0)
        self.bar(-5, -2)
        self.assertEqual((self.x.gaps, self.x.possible), (0, 0))

    def test_dif_weaker_despite_stronger_dea(self):
        self.bar(6, 2, 12)
        self.bar(0.5, 2, 10)
        self.bar(4, 3, 13)
        self.bar(3, 3, 13)
        self.assertEqual(self.x.bias.side, -1)
        self.bar(0.4, 0.6, 11)
        self.assertEqual(self.x.bias.side, -1)
        self.bar(6.1, 2, 14)
        self.assertIsNone(self.x.bias)

    def test_no_new_price_extreme(self):
        for d, p in ((6, 12), (0.5, 10), (4, 11), (3, 11)):
            self.bar(d, 2, p)
        self.assertIsNone(self.x.event)

    def test_nested_order_and_expiry(self):
        def event(s, start, reset, end):
            return Divergence(
                s, Unit(start, start, 1, 3), reset, Unit(reset + 1, end, 2, 2), end
            )

        mid = event(1, 1, 10, 22)
        self.assertTrue(nested(mid, event(1, 10, 13, 16), 22, 10))
        self.assertFalse(nested(mid, event(1, 9, 13, 16), 22, 10))
        self.assertFalse(nested(mid, event(-1, 10, 13, 16), 22, 10))
        self.assertFalse(nested(mid, event(1, 10, 13, 16), 27, 10))

    def test_no_incomplete_higher_candle(self):
        x = Level(Config(), 4, MIN)
        for i in range(3):
            x.feed([i * MIN, 1, 3, 1, 2], MIN)
        self.assertFalse(x.bars)
        x.feed([3 * MIN, 1, 4, 1, 3], MIN)
        self.assertEqual(x.bars[0][:5], (0, 1, 4, 1, 3))

    @unittest.skipUnless((DATA / "BTC_15m.json.gz").exists(), "needs local archive")
    def test_may_rejection_without_future_data(self):
        step = 15 * MIN
        end = stamp("2026-05-19T07:15")
        e = Engine(Config(), step)
        for row in load("BTC_15m", step):
            if row[0] >= end:
                break
            e.update(row)
        self.assertIsNone(e.pending)
        q = next(x for x in e.rejected.values() if x["signal"] == end)
        self.assertEqual(q["side"], 1)
        self.assertEqual(q["zone"], -1)
        self.assertEqual([x[1] for x in q["reasons"]], [64, 48])
        self.assertEqual([x.completed for x in e.context[1:3]], [1, 1])
        self.assertEqual(e.long.bias.side, -1)
        self.assertEqual(e.long.bias.confirmed, stamp("2026-05-07T16:00"))
        self.assertTrue(e.qualified())
        e.long.bias = None
        self.assertEqual(e.veto(1)[0][1].span, 12 * 60 * MIN)


if __name__ == "__main__":
    unittest.main()
