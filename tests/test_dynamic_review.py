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
        # Reuse only the raw minute candles in the tracked snapshots. Never feed
        # report signals or precomputed indicators into the offline replay.
        data, _ = json.JSONDecoder().raw_decode(review.OUT.read_text("utf-8").split("const D = ", 1)[1])
        cls.nq_45m = [p["ohlc"] for c in data["cards"] if c["market"] == "NQ"
                      for p in c["stack"] if p["lv"] == "45m"]
        probes = data["meta"]["probes"]
        cls.nq_july = next(p["ohlc"] for p in probes["NQ-S-29756760"]["stack"] if p["lv"] == "15m")
        cls.btc_march = {p["lv"]: p["ohlc"] for p in probes["BTC-29571120"]["stack"]}
        cls.minutes = {}
        for c in data["cards"]:
            if c["market"] != "BTC" or c["entry_t"] * MIN >= stamp("2025-04-10"):
                continue
            for p in c["stack"]:
                if p["lv"] in ("30m", "45m"):
                    n = int(p["lv"][:-1])
                    rows = json.loads(gzip.decompress(base64.b64decode(p["ohlc"])))
                    cls.minutes[n] = [[t * MIN, *values, (t + n) * MIN] for t, *values in rows]
        cls.mk = cls.market("2025-04-10")
        cls.catalog = cls.mk.catalog()
        cls.orders = cls.mk.run(cls.catalog)[0]

    @classmethod
    def market(cls, through):
        end = stamp(through)
        rows = [r for r in cls.hourly if r[0] + HOUR <= end]
        with patch.object(review, "load_btc", return_value=(rows, [])):
            mk = review.build_btc()
        for n, bars in cls.minutes.items():
            mk.levels[n] = Level(n, [b for b in bars if b[5] <= end])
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
        for snapshot in self.nq_45m:
            bars = []
            for t, *ohlc in json.loads(gzip.decompress(base64.b64decode(snapshot))):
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
        long, short, again = mk.run([st])[0]
        self.assertEqual((long["exit_t"], short["entry_t"]), (st["sig"], st["sig"]))
        self.assertEqual((short["exit_t"], again["entry_t"]), (stamp("2026-11-30 23:00"),) * 2)
        self.assertFalse(short["inside"])

    def test_same_direction_stage_confirmed_on_two_levels_is_one_observation(self):
        mk = self.nq_market("2026-12-02")
        # Without the smaller nested tops the March long is still open in November.
        long, = mk.run([])[0]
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
    def reaction(start, renewed=True):
        # Synthetic parent only: isolate the first layer from the real NQ lower-level pair.
        prices = [100] * 40 + [75] * 60 + [50 if renewed else 75] * 36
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
        mk = self.market(review.utc(end))
        for n in (90, 15):
            rows = json.loads(gzip.decompress(base64.b64decode(self.btc_march[f"{n}m"])))
            mk.levels[n] = Level(n, [[t * MIN, *values, (t + n) * MIN] for t, *values in rows if (t + n) * MIN <= end])
        st = next(s for s in mk.catalog() if s["sig"] == end and s["L"].m == 90)
        M = mk.levels[1080]
        self.assertEqual(M.last_return(end)["seg"], -1)
        self.assertTrue(0 < M.dea[-1] < M.band[-1])
        self.assertFalse(M.on_return_side(end, -1))
        self.assertIsNone(mk.fresh(st, set()))

    def test_three_levels_need_both_a_slow_return_and_a_renewed_parent(self):
        end = stamp("2026-07-31 02:00")
        mk = self.nq_market(review.utc(end))
        rows = [[t * MIN, *ohlc] for t, *ohlc in json.loads(gzip.decompress(base64.b64decode(self.nq_july)))
                if (t + 15) * MIN <= end]
        mk.minute_feeds.append(Level(15, review.session_bars(rows, 15, 15 * MIN)))
        st = next(s for s in mk.catalog() if s["sig"] == stamp("2026-07-30 10:00"))
        t, start = st["sig"], st["ev"]["u1"]["start"]
        self.assertEqual(mk.terminal(st, mk.levels[720]), start)
        self.assertFalse(mk.counters([st], []))
        with patch.object(mk, "mains", [720]):
            mk.levels[720] = self.reaction(start, renewed=False)
            self.assertIsNone(mk.counter_context(st, t))
            mk.levels[720] = self.reaction(start)
            self.assertIsNotNone(mk.counter_context(st, t))
            early = dict(st["ev"], u1=dict(st["ev"]["u1"], start=start - MIN))
            self.assertIsNone(mk.counter_context(dict(st, ev=early), t))

    def test_internal_long_waits_for_confirmation_and_first_open_after_single_returns(self):
        rows = [[t * MIN, *ohlc] for t, *ohlc in json.loads(gzip.decompress(base64.b64decode(self.nq_july)))]
        entry, exit_t = stamp("2026-07-30 10:00"), stamp("2026-07-31 01:00")
        for end, status in [(entry, None), (entry + HOUR, "open"), (exit_t, "pending"), (exit_t + HOUR, "target")]:
            with self.subTest(end=end):
                mk = self.nq_market(review.utc(end))
                minute = [r for r in rows if r[0] + 15 * MIN <= end]
                mk.minute_feeds.append(Level(15, review.session_bars(minute, 15, 15 * MIN)))
                main = mk.run([])[0]
                catalog = [s for s in mk.catalog() if s["sig"] >= entry]
                if catalog:
                    mk.levels[720] = self.reaction(catalog[0]["ev"]["u1"]["start"])
                short = mk.counters(catalog + catalog, main)
                if status is None:
                    self.assertFalse(short)
                    continue
                order, = short
                self.assertEqual((order["d"], order["entry_t"], order["exit_kind"]), (1, entry, status))
                self.assertEqual((order["st"]["outer"], order["st"]["inner"]), (2, 2))
                self.assertEqual(order["exit_t"], exit_t if status == "target" else None)
                self.assertEqual(order["entry"], mk.fill(entry)[1])
                self.assertEqual(order["parent"], main[-1]["id"])
                self.assertIsNone(main[-1]["exit_t"])
                if status == "target":
                    self.assertEqual(order["exit"], mk.fill(exit_t)[1])
                    self.assertEqual(mk.counters(catalog, [order]), [])
                    st = order["st"]
                    late = dict(st, sig=exit_t)
                    self.assertFalse(mk.counters([late], []))
                    failed = dict(st, e2=dict(st["e2"], invalid=entry + HOUR))
                    stopped, = mk.counters([failed], [])
                    self.assertEqual((stopped["exit_kind"], stopped["exit_t"]), ("dif", entry + HOUR))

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

    def test_january_current_level_wins_and_only_the_two_nested_cycles_count(self):
        first, short = self.orders[:2]
        st = short["st"]
        self.assertEqual({s["L"].m for s in self.catalog if s["sig"] == st["sig"]}, {1440, 180})
        again = self.mk.run(list(reversed(self.catalog)))[0][1]
        self.assertIs(st, again["st"])
        self.assertEqual(review.path(short["M"], st), "32h → 3h → 30m")
        self.assertLess(st["L"].m, first["st"]["L"].m / 2)
        self.assertTrue(short["phase"])
        self.assertIsNone(short["z"])
        self.assertTrue(st["ev"]["double"])
        self.assertFalse(st["e2"]["double"])
        self.assertLessEqual(st["ev"]["u2"]["start"], st["e2"]["u1"]["start"])
        self.assertEqual(st["ev"]["u2"]["price"], st["e2"]["u2"]["price"])
        self.assertLess(st["ev"]["confirm"], st["pivot"])
        self.assertEqual((short["signal"], short["id"]), (stamp("2025-01-27"), "BTC-28965600"))

    def test_false_nesting_outside_u2_or_at_a_different_wick_is_rejected(self):
        st = self.orders[1]["st"]
        ev, pt = st["ev"], st["extreme"]
        for changes in ({"start": st["e2"]["u1"]["start"] + MIN}, {"price": ev["u2"]["price"] + 1}):
            bad = dict(ev, u2=dict(ev["u2"], **changes))
            self.assertEqual(self.mk.nested(st["L"], bad, -1, pt, st["pivot"]), (None, None))
        self.assertEqual(self.mk.nested(st["L"], ev, -1, pt + HOUR, st["pivot"]), (None, None))

    def test_original_pressure_ends_march_bounce_without_relaxing_the_stop(self):
        _, january, bounce, decline, _ = self.orders
        _, control = self.mk.chain([january["st"], bounce["st"]], {})
        self.assertEqual((control["exit_kind"], control["exit_t"]), ("price", stamp("2025-04-07 07:00")))
        self.assertEqual(bounce["stop"], control["stop"])
        self.assertEqual((bounce["M"].m, bounce["active"].m), (1920, 8640))
        self.assertEqual([p["M"].m for p in bounce["transfers"]], [5760, 8640])
        self.assertEqual((bounce["exit_kind"], bounce["exit_t"]), ("reverse", stamp("2025-03-27")))
        self.assertEqual((decline["d"], decline["st"]["reaction"].m), (-1, 1080))
        self.assertGreater(bounce["exit"], bounce["entry"])
        week = self.mk.levels[WEEK].last_return(stamp("2025-04-01"))
        self.assertEqual((week["t"], week["n"]), (stamp("2025-03-31"), 2))
        self.assertGreater(week["t"], bounce["exit_t"])

    def test_ordinary_reversal_must_end_the_held_move(self):
        _, short, bounce, *_ = self.orders
        st = bounce["st"]
        self.assertTrue(self.mk.ends_move(short, st))
        early = dict(st["ev"], u1=dict(st["ev"]["u1"], start=short["entry_t"] - MIN))
        local = dict(st["ev"], u2=dict(st["ev"]["u2"], price=st["ev"]["u2"]["price"] + 1))
        for ev in (early, local):
            order, = self.mk.chain([short["st"], dict(st, ev=ev)], {})
            self.assertIsNone(order["exit_st"])

    def test_hidden_retest_then_first_generation_end_requires_actual_support(self):
        decline, rebound = self.orders[-2:]
        self.assertIsNone(self.mk.hidden_reaction(decline["st"], stamp("2025-04-02 23:00")))
        self.assertEqual(decline["hidden"], stamp("2025-04-03"))
        st = rebound["st"]
        self.assertEqual(review.path(rebound["M"], st), "32h → 12h → 6h → 3h")
        self.assertEqual((st["test"]["first"]["at"], st["extreme"]),
                         (stamp("2025-04-07 07:00"), stamp("2025-04-09 01:00")))
        self.assertEqual((rebound["d"], rebound["entry_t"], rebound["active"].m), (1, stamp("2025-04-09 12:00"), 8640))
        self.assertLess(st["support"]["z"]["t"], rebound["entry_t"])
        self.assertLess(st["test"]["second"]["height"], st["test"]["first"]["height"])
        self.assertFalse(self.mk.events(st["K"], 1, st["test"]["first"]["at"], st["sig"]))
        with patch.object(self.mk, "mains", [m for m in self.mk.mains if m <= 1920]):
            self.assertIsNone(self.mk.stage_turn(decline["M"], st, decline["st"]))

    def test_stage_market_evidence_is_independent_of_the_previous_order(self):
        turns = [s for s in self.mk.stage_signals() if s["M"].m == 1920]
        first, second = self.mk.chain(turns, {})
        self.assertEqual((first["id"], second["id"]), ("BTC-29050560", "BTC-29070000"))
        self.assertEqual(first["exit"], second["entry"])
        only_end, = self.mk.chain([second["st"]], {})
        self.assertEqual(only_end["entry_t"], second["entry_t"])
        self.assertIsNone(self.mk.stage_turn(second["M"], second["st"]))

    def test_no_early_trade_at_first_low_or_before_next_open(self):
        for through, kind in (("2025-04-07 10:00", "open"), ("2025-04-09 12:00", "pending")):
            with self.subTest(through=through):
                mk = self.market(through)
                short = mk.run(mk.catalog())[0][-1]
                self.assertEqual((short["id"], short["exit_kind"]), ("BTC-29050560", kind))
                self.assertIsNone(short["exit"])
                self.assertIsNone(short["exit_t"])
                self.assertNotIn("reverse_id", review.card(mk, short))

    def test_reversal_ids_execution_and_charts_stay_linked(self):
        for prev, nxt in zip(self.orders, self.orders[1:]):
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

    def test_target_and_failed_single_close_without_an_automatic_reversal(self):
        st = self.orders[1]["st"]
        target, = self.mk.chain([st], {})
        self.assertEqual(target["exit_kind"], "target")
        self.assertIsNone(target["exit_st"])
        failure = st["sig"] + HOUR
        stopped, = self.mk.chain([dict(st, ev=dict(st["ev"], invalid=failure))], {})
        self.assertEqual((stopped["exit_kind"], stopped["exit_t"]), ("dif", failure))
        self.assertIsNone(stopped["exit_st"])
