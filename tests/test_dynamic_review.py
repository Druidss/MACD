import base64
import gzip
import json
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from scripts import dynamic_review as review
from scripts.dynamic_review import DAY, HOUR, MIN, WEEK, Level


def stamp(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=UTC).timestamp() * 1000)


class DynamicReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with gzip.open(review.DATA / "btc/BTC_1H.json.gz") as f:
            cls.hourly = json.load(f)
        # Reuse only the raw minute candles in the tracked snapshot, taken from the
        # panels of the trades that need them. Never feed report signals or
        # precomputed indicators into the offline replay.
        data, _ = json.JSONDecoder().raw_decode(review.OUT.read_text("utf-8").split("const D = ", 1)[1])
        sources = [(c["id"], c["stack"]) for c in data["cards"]] + [(k, p["stack"]) for k, p in data["meta"]["probes"].items()]
        cls.panels = {(key, p["lv"]): p["ohlc"] for key, stack in sources for p in stack if p["lv"].endswith("m")}
        cls.mk = cls.market("2025-04-10", ("BTC-H-29028480", "45m"))
        cls.catalog = cls.mk.catalog()
        cls.orders = cls.mk.run(cls.catalog)[0]
        cls.cover = list(cls.mk.hedges)  # later chain() calls replace mk.hedges
        cls.top = cls.market("2026-07-01", ("BTC-H-29502840", "90m"), ("BTC-29636160", "45m"))
        cls.cores = {t["id"]: t for t in cls.top.run(cls.top.catalog())[0]}
        cls.hedges = {t["id"]: t for t in cls.top.hedges}

    @classmethod
    def candles(cls, key):
        return json.loads(gzip.decompress(base64.b64decode(cls.panels[key])))

    @classmethod
    def market(cls, through, *panels):
        end = stamp(through)
        rows = [r for r in cls.hourly if r[0] + HOUR <= end]
        with patch.object(review, "load_btc", return_value=(rows, [])):
            mk = review.build_btc()
        for key in panels:
            n = int(key[1][:-1])
            mk.levels[n] = Level(n, [[t * MIN, *values, (t + n) * MIN] for t, *values in cls.candles(key)
                                     if (t + n) * MIN <= end])
        return mk

    def test_only_completed_calendar_weeks_including_ny_dst(self):
        monday = stamp("2025-03-10")
        btc = [[monday + i * HOUR, 1, 2, 1, 2] for i in range(168)]
        self.assertEqual(review.week_bars(btc[:-1]), [])
        week, = review.week_bars(btc)
        self.assertEqual((week[0], week[5]), (monday, monday + 7 * DAY))
        nq = [[monday + i * DAY, 1, 2, 1, 2] for i in range(5)]
        self.assertEqual(review.week_bars(nq[:-1], futures=True), [])
        week, = review.week_bars(nq, futures=True)
        self.assertEqual((week[0], week[5]), (stamp("2025-03-09 22:00"), stamp("2025-03-14 21:00")))

    def test_nq_minute_slots_require_complete_candles_and_exclude_maintenance(self):
        start = stamp("2025-03-09 22:00")
        rows = [[start + i * 15 * MIN, 10, 10 + i, 9, 10] for i in range(93)]
        bars = review.session_bars(rows, 90, 15 * MIN)
        self.assertEqual(bars[0], [start, 10, 15, 9, 10, start + 90 * MIN])
        self.assertEqual(bars[-1], [start + 1350 * MIN, 10, 101, 9, 10, start + 23 * HOUR])
        self.assertEqual(review.session_bars(rows[:2] + rows[3:11], 90, 15 * MIN), [])

    @staticmethod
    def nq_market(through):
        end = stamp(through)
        with gzip.open(review.DATA / "nq/NQ_1H.json.gz") as f:
            hourly = [b for b in json.load(f) if b[0] % HOUR == 0 and b[0] + HOUR <= end]
        days = json.loads((review.DATA / "nq/NQ_1D.json").read_text("utf-8"))
        daily = [b for b in days if review.ny_hour(b[0], 17) <= end]
        with patch.object(review, "load_nq", return_value=(hourly, daily, ())):
            return review.build_nq()

    def test_nq_first_generation_can_end_from_flat_only_after_the_relaunch(self):
        mk = self.nq_market("2026-03-31 07:00")
        order, = mk.run([])[0]
        st = order["st"]
        self.assertEqual((order["id"], order["d"], order["active"].m), ("NQ-29582280", 1, 6 * 1440))
        self.assertLessEqual(st["leg"], st["test"]["first"]["at"])
        self.assertIsNone(st["hidden"])
        self.assertNotIn("隐形", review.card(mk, order)["entry_rule"])
        early = dict(st["test"], first=dict(st["test"]["first"], at=st["leg"] - HOUR))
        self.assertIsNone(mk.stage_turn(order["M"], dict(st, test=early)))

    def test_nq_transmission_needs_both_cycles_inside_the_same_first_generation_peak(self):
        mk = self.nq_market("2026-12-02")
        for key in (k for k in self.panels if k[0].startswith("NQ-") and k[1] == "45m"):
            bars = []
            for t, *ohlc in self.candles(key):
                end = datetime.fromtimestamp((t + 45) * 60, review.NY)
                if end.hour == 17:
                    end = end.replace(minute=0)
                bars.append([t * MIN, *ohlc, int(end.timestamp() * 1000)])
            mk.minute_feeds.append(Level(45, bars))
        st, = (s for s in mk.catalog() if s["sig"] == stamp("2026-10-08 11:00"))
        event, pt, main = st["ev"], st["extreme"], mk.levels[6 * 1440]
        self.assertIsNone(mk.terminal(st, main))
        via, = mk.transmissions(st)
        self.assertEqual(review.path(main, via), "6D → 2D → 4h → 45m")
        self.assertLessEqual(mk.terminal(via, main), via["via_first"])
        self.assertLessEqual(via["via_start"], event["u1"]["start"])
        self.assertLessEqual(via["via"].close_t[via["via"].at(pt) + 1], via["sig"])
        for bad in (dict(event, u1=dict(event["u1"], start=via["via_start"] - MIN)),
                    dict(event, u2=dict(event["u2"], price=event["u2"]["price"] - 1))):
            self.assertFalse(list(mk.transmissions(dict(st, ev=bad))))
        # Held alone, the March 6D long is ended by the transmission at the same open.
        launch = mk.run([])[0][0]["st"]
        long, short = mk.chain([launch, via], {})
        self.assertEqual((long["exit_t"], short["entry_t"]), (st["sig"], st["sig"]))
        self.assertIs(long["exit_st"], via)
        self.assertEqual((long["exit_kind"], short["d"], short["exit_t"]), ("reverse", -1, None))

    def test_same_direction_stage_confirmed_on_two_levels_is_one_observation(self):
        mk = self.nq_market("2026-12-02")
        launch = mk.run([])[0][0]["st"]
        turns = [s for s in mk.stage_signals() if s["side"] > 0 and s["sig"] > launch["sig"]]
        self.assertEqual({s["M"].m for s in turns}, {6 * 1440, 8 * 1440})
        long, = mk.chain([launch, *turns], {})
        seen, = long["inside"].values()
        self.assertIsNone(long["exit_t"])
        self.assertEqual((seen["turn"], seen["side"], seen["t"]), ("start", "多", stamp("2026-11-30 22:00") // MIN))

    def test_realized_returns_reinvest_without_open_or_pending_marks(self):
        trades = [{"exit_t": HOUR, "pct": 10}, {"exit_t": 2 * HOUR, "pct": -10},
                  {"exit_t": None, "pct": 40}, {"exit_t": None, "pct": -3}]
        rates = review.realized_returns(trades)
        self.assertEqual(rates["simple"], 0)
        self.assertAlmostEqual(rates["compound"], -1)
        self.assertEqual(review.realized_returns(trades[2:]), {"simple": None, "compound": None})

    @staticmethod
    def reaction(start):
        # Synthetic 12h level: a fall, a pause back toward zero, then a renewed fall.
        prices = [100] * 40 + [75] * 60 + [50] * 36
        return Level(720, [[start + i * 12 * HOUR, c, c + 1, c - 1, c, start + (i + 1) * 12 * HOUR]
                           for i, c in enumerate(prices, -100)])

    def test_band_expansion_and_first_return_do_not_confirm_a_terminal_turn(self):
        level = self.reaction(101 * 12 * HOUR)
        z, = level.zeros
        self.assertEqual(level.last_return(z["t"] - MIN), None)
        self.assertIsNone(level.reaction_return(z["t"]))
        self.assertEqual(level.reaction_return(level.close_t[100]), z)
        bars = level.bars[:50]
        bars[-1][2] += 160
        expanded = Level(720, bars)
        self.assertLess(abs(expanded.dea[-1]), expanded.band[-1])
        self.assertGreater(abs(expanded.dea[-1]), abs(expanded.dea[-2]))
        self.assertFalse(expanded.zeros)

    def test_in_band_slow_cross_is_not_a_new_entry_toward_zero(self):
        end = stamp("2026-03-23 12:00")
        mk = self.market("2026-03-23 12:00", ("BTC-29571120", "90m"), ("BTC-29571120", "15m"))
        st = next(s for s in mk.catalog() if s["sig"] == end and s["L"].m == 90)
        M = mk.levels[1080]
        self.assertEqual(M.last_return(end)["seg"], -1)
        self.assertTrue(0 < M.dea[-1] < M.band[-1])
        self.assertFalse(M.on_return_side(end, -1))
        self.assertIsNone(mk.fresh(st, set()))

    def test_later_low_and_dif_failure_do_not_rewrite_the_confirmed_wave(self):
        confirmation = stamp("2017-08-21 10:00")
        bars = review.epoch_bars(self.hourly[:200], HOUR, 120)
        prefix = Level(120, [b for b in bars if b[5] <= confirmation])
        full = Level(120, bars)
        event = next(e for e in full.events if e["confirm"] == confirmation)
        self.assertEqual(event["u2"], prefix.events[-1]["u2"])
        self.assertLess(min(b[3] for b in bars if confirmation < b[5] <= event["invalid"]), event["u2"]["price"])
        self.assertLess(event["u2"]["power"], event["u1"]["power"])
        self.assertTrue(review.ok(event, confirmation))
        self.assertFalse(review.ok(event, event["invalid"]))

    def test_unfinished_dif_turn_and_open_swing_are_not_signals(self):
        bars = review.epoch_bars(self.hourly[:1000], HOUR, 180)
        level = Level(180, bars)
        event = level.events[0]
        prefix = Level(180, bars[:level.at(event["confirm"])])
        self.assertLess(event["u2"]["at"], prefix.close_t[-1])
        self.assertFalse(prefix.events)
        rising = [[i * HOUR, v, v, v, v] for i, v in enumerate([100, 104, 108])]
        self.assertEqual(review.zigzag(rising, .03), [(-1, 0, 2 * HOUR)])

    def test_nondivergent_cycle_becomes_the_next_reference(self):
        closes = [100] * 40 + [110] * 60 + [130] * 60 + [145] * 15
        bars = [[i * HOUR, c, c + 1, c - 1, c, (i + 1) * HOUR] for i, c in enumerate(closes)]
        event, = Level(60, bars).events
        self.assertEqual((event["u1"]["price"], event["u2"]["price"]), (131, 146))
        self.assertEqual(event["prior"]["price"], 111)
        self.assertEqual(review.unit_count(event, event["prior"]["start"]), 3)
        self.assertEqual(review.unit_count(event, event["prior"]["start"] + MIN), 2)
        self.assertFalse(self.mk.events(self.mk.levels[720], -1, stamp("2025-01-01"), stamp("2025-01-31")))

    def test_larger_stage_three_end_reverses_a_smaller_core_at_its_extreme(self):
        long, short = self.orders[:2]
        st, week = short["st"], self.mk.levels[WEEK]
        self.assertEqual((review.path(short["M"], st), st["forming"]), ("1W → 1D → 2h", True))
        self.assertIs(long["exit_st"], st)
        self.assertEqual((long["exit_kind"], long["active"].m, short["active"]), ("reverse", 1920, week))
        self.assertEqual((short["id"], short["entry_t"]), ("BTC-28956480", stamp("2025-01-20 16:00")))
        # The forming 1D pair does not end the 32h move itself; it ends the 1W stage three
        # at the long's actual high.
        self.assertFalse(self.mk.terminal(st, long["active"]))
        self.assertTrue(self.mk.terminal(st, week))
        self.assertTrue(self.mk.at_extreme(long, st))
        local = dict(st["ev"], u2=dict(st["ev"]["u2"], price=st["ev"]["u2"]["price"] - 1))
        self.assertFalse(self.mk.at_extreme(long, dict(st, ev=local)))

    def test_false_nesting_outside_u2_or_at_a_different_wick_is_rejected(self):
        st = self.orders[0]["st"]
        ev, pt, side = st["ev"], st["extreme"], st["side"]
        self.assertEqual(self.mk.nested(st["L"], ev, side, pt, st["pivot"]), (st["K"], st["e2"]))
        for changes in ({"start": st["e2"]["u1"]["start"] + MIN}, {"price": ev["u2"]["price"] + 1}):
            bad = dict(ev, u2=dict(ev["u2"], **changes))
            self.assertEqual(self.mk.nested(st["L"], bad, side, pt, st["pivot"]), (None, None))
        # A pivot past the inner candle that holds the extreme is a different wick.
        self.assertEqual(self.mk.nested(st["L"], ev, side, pt + st["K"].span, st["pivot"]), (None, None))

    def test_small_counter_only_hedges_and_the_hedge_closes_with_its_core(self):
        short = self.orders[1]
        hedge, = self.cover
        st = hedge["st"]
        self.assertEqual((hedge["id"], hedge["parent"], hedge["d"]), ("BTC-H-29028480", short["id"], 1))
        self.assertEqual(review.path(hedge["M"], st), "1W → 8h → 45m")
        self.assertEqual(short["inside"][(1, st["extreme"] // HOUR)]["why"], "8h 不足以反转 1W（至少 1D），开对冲单")
        self.assertEqual((short["exit_kind"], short["exit_st"]["turn"]), ("reverse", "start"))
        self.assertEqual((hedge["exit_kind"], hedge["exit_t"], hedge["exit"]), ("core", short["exit_t"], short["exit"]))
        card = review.card(self.mk, hedge)
        self.assertEqual((card["kind"], card["parent_id"], card["form"]), (3, short["id"], "对冲单 · 短多"))
        self.assertIn("#BTC-28956480（2025-01-20 16:00 UTC）", card["entry_rule"])

    def test_no_early_trade_at_first_low_or_before_next_open(self):
        for through, kind in (("2025-04-07 10:00", "open"), ("2025-04-09 12:00", "pending")):
            with self.subTest(through=through):
                mk = self.market(through, ("BTC-H-29028480", "45m"))
                short = mk.run(mk.catalog())[0][-1]
                self.assertEqual((short["id"], short["exit_kind"]), ("BTC-29050560", kind))
                self.assertIsNone(short["exit"])
                self.assertIsNone(short["exit_t"])
                self.assertNotIn("reverse_id", review.card(mk, short))

    def test_bounce_end_closes_only_a_reaction_core(self):
        long, short = self.orders[2:4]
        turn = short["st"]
        self.assertEqual((long["st"]["turn"], long["active"].m, long["exit_kind"]), ("start", WEEK, "reverse"))
        self.assertEqual((turn["turn"], turn["M"].m, short["entry_t"]), ("start", 1920, stamp("2025-03-27")))
        self.assertIs(long["exit_st"], turn)
        # The same 32h bounce ending is only noted inside a core entered at a nested bottom.
        held, = self.mk.chain([dict(long["st"], turn="end"), turn], {})
        seen, = held["inside"].values()
        self.assertEqual(seen["why"], "核心单在两层底部入场，32h 反弹结束不够反手，需反向两层顶部")
        self.assertEqual((held["exit_kind"], held["exit_t"]), ("price", stamp("2025-04-09")))

    def test_hidden_retest_then_first_generation_end_requires_actual_support(self):
        rebound = self.orders[-1]
        launch = next(s for s in self.mk.stage_signals()
                      if s["M"].m == 1920 and s["turn"] == "start" and s["sig"] == stamp("2025-03-27"))
        self.assertIsNone(self.mk.hidden_reaction(launch, stamp("2025-04-02 23:00")))
        self.assertEqual(self.mk.hidden_reaction(launch, rebound["signal"]), stamp("2025-04-03"))
        st = rebound["st"]
        self.assertEqual(review.path(rebound["M"], st), "32h → 12h → 6h → 3h")
        self.assertEqual((st["test"]["first"]["at"], st["extreme"]),
                         (stamp("2025-04-07 07:00"), stamp("2025-04-09 01:00")))
        self.assertEqual((rebound["d"], rebound["entry_t"], rebound["active"].m), (1, stamp("2025-04-09 12:00"), 8640))
        self.assertLess(st["support"]["z"]["t"], rebound["entry_t"])
        self.assertLess(st["test"]["second"]["height"], st["test"]["first"]["height"])
        self.assertFalse(self.mk.events(st["K"], 1, st["test"]["first"]["at"], st["sig"]))
        with patch.object(self.mk, "mains", [m for m in self.mk.mains if m <= 1920]):
            self.assertIsNone(self.mk.stage_turn(rebound["M"], st, launch))

    def test_stage_market_evidence_is_independent_of_the_previous_order(self):
        turns = [s for s in self.mk.stage_signals() if s["M"].m == 1920]
        first, second = self.mk.chain(turns, {})
        self.assertEqual((first["id"], second["id"]), ("BTC-29050560", "BTC-29070000"))
        self.assertEqual(first["exit"], second["entry"])
        only_end, = self.mk.chain([second["st"]], {})
        self.assertEqual(only_end["entry_t"], second["entry_t"])
        self.assertIsNone(self.mk.stage_turn(second["M"], second["st"]))

    def test_reversal_ids_execution_and_charts_stay_linked(self):
        linked = [(a, b) for a, b in zip(self.orders, self.orders[1:]) if a["exit_st"]]
        self.assertEqual([a["id"] for a, _ in linked], ["BTC-28946880", "BTC-28956480", "BTC-29030400", "BTC-29050560"])
        for prev, nxt in linked:
            self.assertEqual((prev["exit_t"], prev["exit"], prev["exit_st"]),
                             (nxt["entry_t"], nxt["entry"], nxt["st"]))
            card = review.card(self.mk, prev, nxt)
            self.assertEqual(card["reverse_id"], nxt["id"])
            self.assertEqual(card["exit_stack"], review.entry_frame(self.mk, nxt)["stack"])
            self.assertEqual(len({p["lv"] for p in card["stack"]}), 4)
            for p in card["stack"][2:]:
                self.assertEqual(len(p["marks"]), 2)
                for mark in p["marks"]:
                    self.assertIn([mark["t"], mark["v"]], p["pts"])
                    self.assertLessEqual(mark["t"], card["signal"])

    def test_stopped_core_reenters_on_the_next_same_side_confirmation(self):
        stopped, again = self.cores["BTC-29253120"], self.cores["BTC-29330880"]
        # An hourly close beyond the stop came two days before the first 12h close.
        self.assertEqual(self.top.stop_time(-1, stopped["stop"], stopped["entry_t"], None), stamp("2025-10-05 05:00"))
        self.assertEqual((stopped["exit_kind"], stopped["exit_t"], stopped["exit_st"]), ("price", stamp("2025-10-07"), None))
        st = again["st"]
        self.assertEqual((again["again"], again["d"], again["entry_t"]), (stopped["id"], -1, stamp("2025-10-07 16:00")))
        self.assertLessEqual(again["entry_t"], stopped["exit_t"] + 6 * stopped["active"].span)
        self.assertEqual((review.path(again["M"], st), st["forming"]), ("8D → 3D → 1h", True))
        card = review.card(self.top, again)
        self.assertEqual(card["again_id"], stopped["id"])
        self.assertTrue(card["form"].endswith("止损后重新入场"))
        self.assertIn("#BTC-29253120（2025-08-14 16:00 UTC）", card["entry_rule"])
        self.assertTrue(card["entry_line"].startswith("2025-10-07 16:00 开盘"))

    def test_forming_divergence_needs_a_new_extreme_and_at_most_half_the_dif(self):
        st = self.cores["BTC-29330880"]["st"]
        L, ev, e = st["L"], st["ev"], st["e2"]
        args = (-st["side"], e["confirm"], e["u1"]["start"])
        self.assertEqual(L.forming(*args, e["u2"]["price"])["u1"], ev["u1"])
        ratio = ev["u2"]["power"] / ev["u1"]["power"]
        self.assertLess(ratio, review.FORMING)
        with patch.object(review, "FORMING", ratio * 0.9):
            self.assertIsNone(L.forming(*args, e["u2"]["price"]))
        self.assertIsNone(L.forming(*args, ev["u1"]["price"]))

    def test_counter_below_the_core_threshold_opens_only_a_hedge(self):
        core = self.cores["BTC-29330880"]
        small, forming = self.hedges["BTC-H-29389440"], self.hedges["BTC-H-29502840"]
        for hedge, why in ((small, "6h 不足以反转 8D（至少 1D），开对冲单"),
                           (forming, "2D 背离尚在形成，未终结不小于 8D 的阶段三，不反转核心单，开对冲单")):
            with self.subTest(hedge=hedge["id"]):
                self.assertEqual((hedge["parent"], hedge["d"], hedge["exit_kind"]), (core["id"], 1, "price"))
                self.assertEqual(core["inside"][(1, hedge["st"]["extreme"] // HOUR)]["why"], why)
                self.assertLess(hedge["exit_t"], core["exit_t"])
        self.assertTrue(forming["st"]["forming"])
        self.assertEqual((core["exit_kind"], core["exit_t"]), ("target", stamp("2026-03-16")))

    def test_four_day_core_reverses_only_on_a_twelve_hour_or_longer_bottom(self):
        short, long = self.cores["BTC-29636160"], self.cores["BTC-29710800"]
        four, st = self.top.levels[4 * 1440], long["st"]
        self.assertEqual((short["active"], short["exit_kind"]), (four, "reverse"))
        self.assertIs(short["exit_st"], st)
        self.assertEqual((review.path(long["M"], st), long["entry_t"]), ("4D → 18h → 1h", stamp("2026-06-28 12:00")))
        self.assertTrue(st["retest"])
        self.assertTrue(self.top.adequate(four, st["L"]))
        self.assertEqual(self.top.too_small(four, self.top.levels[360]), "6h 不足以反转 4D（至少 12h）")
        whys = [x["why"] for x in short["inside"].values() if x["side"] == "多"]
        self.assertIn("4D 背离尚在形成，未终结不小于 4D 的阶段三，不反转核心单", whys)
        self.assertTrue(self.top.ends_move(short, st))
        early = dict(st["ev"], u1=dict(st["ev"]["u1"], start=short["entry_t"] - MIN))
        local = dict(st["ev"], u2=dict(st["ev"]["u2"], price=st["ev"]["u2"]["price"] + 1))
        for ev in (early, local):
            self.assertFalse(self.top.ends_move(short, dict(st, ev=ev)))
        card = review.card(self.top, long)
        self.assertEqual((card["retest"], card["start"]), (True, st["ev"]["u1"]["start"] // MIN))
