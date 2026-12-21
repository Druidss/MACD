"""Dynamic main-level review for BTC and NQ.

Applies the framework in docs/momentum/README.md and writes
output/momentum/review.html.

Distinguish a divergence nested in a second cycle from a retest within
one cycle during a stage-three reversal. Invalidation and target exits go
flat. Higher-level handoffs never rewrite the original entry evidence.
Times are UTC milliseconds in the engine and UTC minutes in the report.
"""

import base64
import gzip
import json
import math
import time
import urllib.parse
import urllib.request
import warnings
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__:
    from . import momentum_data
else:
    import momentum_data

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CACHE = ROOT / "output/momentum/data"
OUT = ROOT / "output/momentum/review.html"
MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
NY = ZoneInfo("America/New_York")
START = int(datetime(2025, 1, 1, tzinfo=UTC).timestamp() * 1000)
NOW = int(time.time() * 1000)

WEEK = 7 * 1440
MAINS = (720, 960, 1080, 1440, 1920, 2880, 4320, 5760, 8640, WEEK, 11520)
MINUTE_LEVELS = (15, 30, 45, 90)
BAND, WIDEN = 0.25, 0.12
DEPART = 1.6  # a DEA must leave the band by this multiple before a return counts
DEPART_SLOW = 1.25  # 3D and longer move less relative to their wider band
UNIT = 1.6  # a reference cycle (U1) must leave the band by this multiple
OPEN = 1.25  # a cycle opens once DIF leaves the band by this multiple
APPROACH = 2.5  # main DEA counts as near zero within this multiple of the band
CHILD = (2, 12)  # single-divergence level inside the main level
NEST = (2, 16)  # nested level inside the single-divergence level
EQUAL, WEAK = 0.003, 0.7  # weak double top/bottom: within 0.3%, DIF at most 70%
FORMING = 0.5  # an unconfirmed large-level divergence must show at most half of U1's DIF
PIVOT = {"BTC": 0.03, "NQ": 0.015}
CORE = 720  # core orders are confirmed on 12h or longer and stop only on a 12h close
REVERSE = 8  # a core reverses only on a first generation within 1/2..1/8 of its level (4D needs >= 12h)


def label(m):
    if m == WEEK:
        return "1W"
    if m % 1440 == 0:
        return f"{m // 1440}D"
    if m % 60 == 0:
        return f"{m // 60}h"
    return f"{m}m"


def utc(t):
    return datetime.fromtimestamp(t / 1000, UTC).strftime("%Y-%m-%d %H:%M") if t else ""


def ticket(tid):
    """Trade IDs end with the fill's UTC minute; always show that time next to them."""
    return f"#{tid}（{utc(int(tid.rsplit('-', 1)[1]) * MIN)} UTC）"


def realized_returns(trades):
    rates = [t["pct"] for t in trades if t["exit_t"] is not None]
    if not rates:
        return {"simple": None, "compound": None}
    return {"simple": math.fsum(rates), "compound": (math.prod(1 + p / 100 for p in rates) - 1) * 100}


# ---------------------------------------------------------------- data

def get_json(url, retries=4):
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(1 + i)


def binance(symbol, interval, step, start):
    wins = []
    t = start
    while t < NOW:
        wins.append(t)
        t += step * 1000

    def one(s):
        q = urllib.parse.urlencode(
            {"symbol": symbol, "interval": interval, "startTime": s, "endTime": s + step * 1000 - 1, "limit": 1000}
        )
        return get_json("https://data-api.binance.vision/api/v3/klines?" + q)

    rows = {}
    with ThreadPoolExecutor(8) as ex:
        for chunk in ex.map(one, wins):
            for r in chunk:
                rows[int(r[0])] = [int(r[0]), *map(float, r[1:6])]
    return [rows[k] for k in sorted(rows) if k + step <= NOW]


def yahoo(symbol, interval, rng):
    q = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range={rng}&interval={interval}"
    r = get_json(q)["chart"]["result"][0]
    qt = r["indicators"]["quote"][0]
    out = []
    for i, ts in enumerate(r["timestamp"]):
        vals = [qt[k][i] for k in ("open", "high", "low", "close")]
        if any(v is None or v <= 0 for v in vals):
            continue
        out.append([ts * 1000, *vals, qt["volume"][i] or 0])
    return out


def merge(*parts):
    rows = {}
    for p in parts:
        for r in p:
            rows[int(r[0])] = r
    return [rows[k] for k in sorted(rows)]


def load_btc():
    with gzip.open(DATA / "btc/BTC_1H.json.gz") as f:
        h1 = json.load(f)
    h1 = merge(h1, binance("BTCUSDT", "1h", HOUR, h1[-1][0]))
    h1 = [r for r in h1 if r[0] + HOUR <= NOW]
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / "BTC_15m_dyn.json.gz"
    start = int(datetime(2024, 9, 1, tzinfo=UTC).timestamp() * 1000)
    seed = p if p.exists() else CACHE / "BTC_15m.json.gz"
    m15 = []
    if seed.exists():
        with gzip.open(seed) as f:
            m15 = [r for r in json.load(f) if start <= r[0] and r[0] + 15 * MIN <= NOW]
    since = m15[-1][0] if m15 and m15[0][0] == start else start
    m15 = merge(m15, binance("BTCUSDT", "15m", 15 * MIN, since))
    with gzip.open(p, "wt") as f:
        json.dump(m15, f, separators=(",", ":"))
    return h1, m15


def load_nq():
    with gzip.open(DATA / "nq/NQ_1H.json.gz") as f:
        h1 = json.load(f)
    h1 = merge(h1, yahoo("NQ=F", "1h", "730d"))
    h1 = [r for r in h1 if r[0] % HOUR == 0 and r[0] + HOUR <= NOW]
    with open(DATA / "nq/NQ_1D.json") as f:
        d1 = json.load(f)
    fresh = [[r[0] // 86_400_000 * 86_400_000, *r[1:]] for r in yahoo("NQ=F", "1d", "2y")]
    d1 = merge(d1, fresh)
    d1 = [r for r in d1 if ny_hour(r[0], 17) <= NOW]

    # The two continuous contracts can roll on different days. Do not seed a
    # Yahoo DIF with BARS candles, or use the back-adjusted hist archive.
    CACHE.mkdir(parents=True, exist_ok=True)
    archive = CACHE / "NQ_recent_15m.json.gz"
    if not archive.exists():
        momentum_data.recent_nq(rebuild=False)
    historical = momentum_data.existing(archive)
    step = 15 * MIN
    recent = merge(momentum_data.existing(CACHE / "NQ_15m.json.gz"),
                   momentum_data.existing(DATA / "nq/NQ_15m.json.gz"),
                   momentum_data.existing(CACHE / "NQ_dyn_15m.json.gz"), yahoo("NQ=F", "15m", "60d"))
    recent = [b for b in recent if b[0] > historical[-1][0] and b[0] % step == 0 and b[0] + step <= NOW]
    momentum_data.save("NQ_dyn_15m", recent)
    return h1, d1, (historical, recent)


# ---------------------------------------------------------- aggregation

def epoch_bars(rows, step, minutes):
    span = minutes * MIN
    out, cur = [], None
    for t, o, h, l, c, *_ in rows:
        s = t // span * span
        if cur and cur[0] != s:
            out.append(cur)
            cur = None
        if cur is None:
            cur = [s, o, h, l, c, s + span]
        else:
            cur[2], cur[3], cur[4] = max(cur[2], h), min(cur[3], l), c
    if cur and cur[5] <= rows[-1][0] + step:
        out.append(cur)
    return out


def session_bars(rows, minutes, step=HOUR):
    """Only complete NY 18:00-based slots, including the shorter final slot at 17:00."""
    def slot(row):
        t = row[0]
        et = datetime.fromtimestamp(t / 1000, NY)
        if et.hour == 17 or (et.weekday() + (et.hour >= 18)) % 7 >= 5:
            return None
        elapsed = (et.hour - 18) % 24 * 60 + et.minute
        start = t - elapsed % minutes * MIN
        return start, min(start + minutes * MIN, t + 23 * HOUR - elapsed * MIN)

    out = []
    for window, group in groupby(rows, slot):
        if window is None:
            continue
        start, end = window
        g = list(group)
        if g[0][0] != start or g[-1][0] + step != end or len(g) * step != end - start:
            continue
        out.append([start, g[0][1], max(b[2] for b in g), min(b[3] for b in g), g[-1][4], end])
    return out


def ny_hour(day, hour):
    """A Yahoo date identifies the NY trading day, not its UTC opening time."""
    local = datetime.fromtimestamp(day / 1000, UTC).replace(tzinfo=NY, hour=hour)
    return int(local.timestamp() * 1000)


def week_bars(rows, *, futures=False):
    """BTC: Monday UTC to Monday UTC. NQ: Sunday 18:00 to Friday 17:00 NY."""
    if not rows:
        return []
    through = ny_hour(rows[-1][0], 17) if futures else rows[-1][0] + HOUR
    out = []
    for monday, group in groupby(rows, lambda r: (r[0] - 4 * DAY) // (7 * DAY) * (7 * DAY) + 4 * DAY):
        start = ny_hour(monday - DAY, 18) if futures else monday
        end = ny_hour(monday + 4 * DAY, 17) if futures else monday + 7 * DAY
        if end > through:
            break
        g = list(group)
        out.append([start, g[0][1], max(r[2] for r in g), min(r[3] for r in g), g[-1][4], end])
    return out


def day_bars(rows, k):
    out = []
    for i in range(0, len(rows) - len(rows) % k if k > 1 else len(rows), k):
        g = rows[i : i + k]
        out.append([ny_hour(g[0][0] - DAY, 18), g[0][1], max(r[2] for r in g), min(r[3] for r in g),
                    g[-1][4], ny_hour(g[-1][0], 17)])
    return out


def zigzag(rows, th):
    """Only completed swings: (high/low, extreme time, reversal known at)."""
    piv, d = [], 0
    hi_t, hi, lo_t, lo = rows[0][0], rows[0][2], rows[0][0], rows[0][3]
    for t, o, h, l, c, *_ in rows[1:]:
        if d == 0:
            if h > hi:
                hi_t, hi = t, h
            if l < lo:
                lo_t, lo = t, l
            if hi >= lo * (1 + th) and lo_t < hi_t:
                d = 1
                piv.append((-1, lo_t, t + HOUR))
            elif lo <= hi * (1 - th) and hi_t < lo_t:
                d = -1
                piv.append((1, hi_t, t + HOUR))
        elif d == 1:
            if h > hi:
                hi_t, hi = t, h
            elif l <= hi * (1 - th):
                piv.append((1, hi_t, t + HOUR))
                d, lo_t, lo = -1, t, l
        else:
            if l < lo:
                lo_t, lo = t, l
            elif h >= lo * (1 + th):
                piv.append((-1, lo_t, t + HOUR))
                d, hi_t, hi = 1, t, h
    return piv


# ------------------------------------------------------------ structure

def ema(last, x, n):
    return x if last is None else last + 2 / (n + 1) * (x - last)


class Level:
    def __init__(self, minutes, bars):
        self.m, self.span, self.bars = minutes, minutes * MIN, bars
        self.depart = DEPART_SLOW if minutes >= 4320 else DEPART
        self.close_t = [b[5] for b in bars]
        self.dif, self.dea, self.band, self.seg = [], [], [], []
        self.events, self.zeros, self.approaching = [], [], []
        self.units = {1: [], -1: []}
        self.rebound = [None] * len(bars)
        near = self.near = []
        fast = slow = dea = tr = None
        prev_c = None
        seg, armed, returns, origin = 0, False, 0, None
        width = 1 + WIDEN * math.log2(minutes)
        for i, (t, o, h, l, c, tc) in enumerate(bars):
            fast, slow = ema(fast, c, 12), ema(slow, c, 26)
            d = fast - slow
            dea = ema(dea, d, 9)
            tr = ema(tr, (max(h, prev_c) - min(l, prev_c)) if prev_c else h - l, 26)
            prev_c = c
            # A reference DIF wave must leave the unscaled band. Only DEA
            # positioning uses the extra tolerance for longer timeframes.
            near.append(tr * BAND / UNIT)
            b = tr * BAND * width
            self.dif.append(d)
            self.dea.append(dea)
            self.band.append(b)
            if i < 35:
                self.seg.append(0)
                self.approaching.append(False)
                continue
            if seg == 0 or -seg * dea > b:
                seg = 1 if dea > 0 else -1
                armed = False
                returns = 0
            s = seg
            self.seg.append(s)
            if s * dea > self.depart * b:
                if not armed:
                    origin = t
                armed = True
            inward = s * (dea - self.dea[i-1]) < 0
            if armed and inward and s * dea <= b:
                returns += 1
                armed = False
                self.zeros.append({"seg": s, "t": tc, "i": i, "n": returns, "origin": origin})
            self.approaching.append(armed and inward and s * dea <= APPROACH * b)
        for s in (1, -1):
            self._cycles(s, near)
        self.events.sort(key=lambda e: e["confirm"])
        self.retests = list(self._retests(near))

    def _cycles(self, s, near):
        """A second unit needs a real DIF return and a new departure on the same segment."""
        prior = first = reset = unit = trough = None
        signals = []
        col = 2 if s > 0 else 3
        for i in range(35, len(self.bars)):
            t, _, _, _, _, tc = self.bars[i]
            b = near[i]
            power, prev = s * self.dif[i], s * self.dif[i - 1]
            # A weak cross can recover. An actual opposite departure with
            # both lines across zero separates segments, even if DEA lags.
            if s * self.dea[i] < -b or (s * self.dea[i] < 0 and power < -OPEN * b):
                for e in signals:
                    e["end"] = tc
                if unit:
                    unit["end"] = tc
                prior = first = reset = unit = trough = None
                signals = []
                continue
            if unit is None:
                if trough is None or power <= s * self.dif[trough]:
                    trough = i
                if power <= OPEN * b or power <= prev:
                    continue
                # The price extreme can precede the close that establishes departure.
                a = min(i, trough + 1)
                k = max(range(a, i + 1), key=lambda j: s * self.bars[j][col])
                unit = {"start": self.bars[a][0], "at": self.bars[k][0], "price": self.bars[k][col],
                        "power": power, "pt": t, "ref": UNIT * b, "known": tc, "end": None}
                self.units[s].append(unit)
            price = self.bars[i][col]
            if s * price > s * unit["price"]:
                unit["price"], unit["at"] = price, t
            if power > unit["power"]:
                unit["power"], unit["pt"] = power, t
            if first and first["power"] >= first["ref"]:
                if power > b:
                    self.rebound[i] = (s, unit["start"], first["start"])
                for e in signals:
                    if e["invalid"] is None and (power >= first["power"] or e["double"] and power > WEAK * first["power"]):
                        e["invalid"] = tc
                gain = s * (unit["price"] - first["price"])
                double = -EQUAL * first["price"] <= gain <= 0 and unit["power"] <= WEAK * first["power"]
                if (power < prev and unit["power"] < first["power"] and (gain > 0 or double)
                        and (not signals or unit["at"] != signals[-1]["u2"]["at"])):
                    e = dict(side=-s, m=self.m, prior=prior, u1=first, reset=reset, u2=dict(unit),
                             confirm=tc, invalid=None, end=None, double=double)
                    signals.append(e)
                    self.events.append(e)
            if power <= b and power < prev:
                for e in signals:
                    e["end"] = tc
                # A non-divergent unit also becomes the next reference; never skip it.
                unit["end"] = tc
                prior = first if first and first["power"] >= first["ref"] else None
                first, reset, unit, trough, signals = unit, tc, None, i, []

    def _retests(self, near):
        """Separated histogram clusters in ONE directional DIF excursion, not U1/U2."""
        first = group = event = None
        for i in range(35, len(self.bars)):
            s = 1 if self.dif[i] > 0 else -1
            power = s * self.dif[i]
            if s * self.dif[i-1] <= 0 or power <= near[i] or s * self.dea[i] <= 0:
                first = group = event = None
                continue
            height = 2 * (power - s * self.dea[i])
            if height <= 0:
                if group:
                    first, group, event = group, None, None
                continue
            t, _, h, l, _, tc = self.bars[i]
            price = h if s > 0 else l
            if not group:
                group = dict(at=t, price=price, power=power, height=height, pt=t)
            if s * (price - group["price"]) > 0:
                group.update(at=t, price=price)
            if height > group["height"]:
                group.update(height=height, pt=t)
            group["power"] = max(power, group["power"])
            if not first:
                continue
            weak = group["power"] < first["power"] and group["height"] <= WEAK * first["height"]
            if event:
                if not weak and event["invalid"] is None:
                    event["invalid"] = tc
            elif (weak and s * (group["price"] - first["price"]) >= -EQUAL * first["price"]
                  and power < s * self.dif[i-1]):
                event = dict(side=-s, first=first, second=dict(group), confirm=tc, invalid=None)
                yield event

    def at(self, t):
        return bisect_right(self.close_t, t) - 1

    def on_return_side(self, t, side):
        i = self.at(t)
        return i >= 0 and self.seg[i] == side and 0 <= side * self.dea[i] <= self.band[i]

    def last_return(self, t, *, active=False):
        i = self.at(t)
        z = next((z for z in reversed(self.zeros) if z["t"] <= t), None)
        if not z:
            return None
        for j in range(z["i"], i + 1):
            if self.seg[j] != z["seg"] or (active and z["seg"] * self.dea[j] > self.depart * self.band[j]):
                return None
        return z

    def reaction_return(self, t):
        """The slow return must belong to this reaction, not an older trip to zero."""
        i = self.at(t)
        phase = self.rebound[i] if i >= 0 else None
        if phase:
            side, start, prior = phase
            z = self.last_return(t)
            if z and z["seg"] == side and prior <= z["t"] <= start:
                return z
        return None

    def one_segment(self, s, a, b):
        """No opposite departure separates a and b, mirroring the cycle reset."""
        for j in range(max(self.at(a), 0), self.at(b) + 1):
            if s * self.dea[j] < -self.near[j] or (s * self.dea[j] < 0 and s * self.dif[j] < -OPEN * self.near[j]):
                return False
        return True

    def forming(self, s, c, inner, price):
        """U2 still running at c: price beyond U1 with clearly weaker DIF. The
        larger level's lucky extreme, confirmed only by a smaller pair."""
        for k, u in enumerate(self.units[s]):
            if u["known"] <= c and u["start"] <= inner and (u["end"] is None or u["end"] > c):
                break
        else:
            return None
        u1 = self.units[s][k - 1] if k else None
        if (not u1 or not u1["end"] or u1["end"] > u["start"] + self.span or u1["power"] < u1["ref"]
                or not self.one_segment(s, u1["start"], c)):
            return None
        a, b = self.at(u["start"]) + 1, self.at(c)
        if b < a:
            return None
        j = max(range(a, b + 1), key=lambda i: s * self.dif[i])
        peak = s * self.dif[j]
        if s * (price - u1["price"]) <= 0 or peak > FORMING * u1["power"]:
            return None
        last = self.at(u["end"]) if u["end"] else len(self.bars) - 1
        invalid = next((self.close_t[i] for i in range(b + 1, last + 1) if s * self.dif[i] >= u1["power"]), None)
        return dict(side=-s, m=self.m, prior=None, u1=u1, reset=u1["end"],
                    u2=dict(start=u["start"], at=None, price=price, power=peak, pt=self.bars[j][0]),
                    confirm=c, invalid=invalid, end=u["end"], double=False, forming=True)


def ok(e, t):
    return e["confirm"] <= t and (e["invalid"] is None or e["invalid"] > t)


class Market:
    def __init__(self, name, base, levels, minute_feeds=()):
        self.name, self.base, self.levels = name, base, levels
        self.minute_feeds = minute_feeds
        self.base_t = [r[0] for r in base]
        self.mains = [m for m in MAINS if m in levels]
        self.swings = [p for p in zigzag(base, PIVOT[name]) if p[1] >= START - 60 * DAY]
        self._idx = {}

    @property
    def scales(self):
        return (*self.levels.values(), *self.minute_feeds)

    def single_levels(self):
        scales = self.scales
        return [L for L in scales if any(CHILD[0] <= m / L.m <= CHILD[1] for m in self.mains)
                and any(NEST[0] <= L.m / K.m <= NEST[1] for K in scales)]

    def display_level(self, L, t):
        if L not in self.minute_feeds:
            return L
        return max((p for p in self.minute_feeds if p.m == L.m and p.bars and p.bars[0][0] <= t),
                   key=lambda p: p.bars[0][0], default=L)

    def fill(self, t):
        i = bisect_left(self.base_t, t)
        return (self.base[i][0], self.base[i][1]) if i < len(self.base) else (None, None)

    def events(self, L, side, a, b):
        key = (L, side)
        if key not in self._idx:
            lst = sorted((e for e in L.events if e["side"] == side), key=lambda e: e["confirm"])
            self._idx[key] = ([e["confirm"] for e in lst], lst)
        ts, lst = self._idx[key]
        return lst[bisect_left(ts, a) : bisect_right(ts, b)]

    def nested(self, L, ev, side, pt, pivot):
        """Earliest child signal whose two cycles both sit inside the single's U2:
        its first cycle cannot precede the renewed departure, and the two
        levels share the same price extreme."""
        start, end = ev["u2"]["start"], ev["end"] or math.inf
        outer = ev["u2"]["at"]
        left = max(pt, outer)
        right = min(pt + HOUR, L.close_t[L.at(outer) + 1])
        if left >= right:
            return None, None
        best = None
        for K in self.scales:
            if not NEST[0] <= L.m / K.m <= NEST[1]:
                continue
            for e in self.events(K, side, start, end):
                if e["u1"]["start"] < start or (ev["double"] and e["double"]):
                    continue
                at = e["u2"]["at"]
                if not (at < right and K.close_t[K.at(at) + 1] > left
                        and math.isclose(e["u2"]["price"], ev["u2"]["price"])):
                    continue
                if K in self.minute_feeds and not self.retest_point(K, e["u1"], 3 if side > 0 else 2):
                    continue
                sig = max(pivot, ev["confirm"], e["confirm"])
                if ok(e, sig) and ok(ev, sig) and (best is None or (sig, -K.m) < best[0]):
                    best = ((sig, -K.m), K, e)
        return best[1:] if best else (None, None)

    def singles_at(self, L, side, pt):
        # A 90m candle can start halfway through the pivot hour.
        evs = self.events(L, side, pt, pt + 60 * L.span)
        col = 3 if side > 0 else 2
        price = self.base[bisect_left(self.base_t, pt)][col]
        return [e for e in evs if e["u2"]["at"] < pt + HOUR and L.close_t[L.at(e["u2"]["at"]) + 1] > pt
                and math.isclose(e["u2"]["price"], price)
                and (L not in self.minute_feeds or self.retest_point(L, e["u1"], col))]

    def catalog(self):
        """Two-layer structures at every swing high and low, one per single level."""
        found, seen = [], set()
        singles = self.single_levels()
        for typ, pt, pivot in self.swings:
            for L in singles:
                best = None
                for ev in self.singles_at(L, -typ, pt):
                    K, e2 = self.nested(L, ev, -typ, pt, pivot)
                    if e2:
                        sig = max(pivot, ev["confirm"], e2["confirm"])
                        if best is None or (sig, -K.m) < (best["sig"], -best["K"].m):
                            best = dict(side=-typ, L=L, ev=ev, K=K, e2=e2, extreme=max(pt, ev["u2"]["at"], e2["u2"]["at"]),
                                        pivot=pivot, sig=sig)
                if best:
                    key = (best["side"], L.m, best["ev"]["confirm"], best["K"].m, best["e2"]["confirm"])
                    if key not in seen:
                        seen.add(key)
                        found.append(best)
        return sorted(found, key=lambda st: (st["sig"], -st["L"].m))

    def forming_catalog(self):
        """A >=12h single still in U2 (lucky extreme) confirmed by a smaller
        two-cycle divergence inside that U2. Intermediate levels are single
        non-divergent arcs, so the nested level can be several generations down."""
        found = []
        singles = [L for L in self.single_levels() if L.m >= CORE and L not in self.minute_feeds]
        for typ, pt, pivot in self.swings:
            side, best = -typ, None
            for K in self.scales:
                for e in self.singles_at(K, side, pt):
                    if e["double"]:
                        continue
                    for L in singles:
                        if L.m < 2 * K.m:
                            continue
                        ev = L.forming(typ, e["confirm"], e["u1"]["start"], e["u2"]["price"])
                        sig = max(pivot, e["confirm"])
                        if not ev or not ok(e, sig) or (ev["invalid"] and ev["invalid"] <= sig):
                            continue
                        ev["u2"]["at"] = e["u2"]["at"]
                        key = (-L.m, sig, -K.m)
                        if best is None or key < best[0]:
                            best = (key, dict(side=side, L=L, ev=ev, K=K, e2=e, extreme=max(pt, e["u2"]["at"]),
                                              pivot=pivot, sig=sig, forming=True))
            if best:
                found.append(best[1])
        return found

    def retest_catalog(self):
        """A >=12h one-cycle retest (separated, weaker histogram at the same or a
        further extreme) with a two-cycle divergence inside after the first test."""
        pivots = {(s, pt // HOUR * HOUR): known for s, pt, known in self.swings}
        found = []
        for R in self.levels.values():
            if R.m < CORE:
                continue
            for r in R.retests:
                side = r["side"]
                col = 3 if side > 0 else 2
                a, b = (self.retest_point(R, r[k], col) for k in ("first", "second"))
                known = b and pivots.get((-side, b["at"] // HOUR * HOUR))
                if not a or not known:
                    continue
                best = None
                for K in self.scales:
                    if 2 * K.m > R.m:
                        continue
                    for e in self.events(K, side, b["at"] - R.span, b["at"] + 4 * R.span):
                        if (e["double"] or e["u1"]["start"] < a["at"] or e["u2"]["at"] // HOUR != b["at"] // HOUR
                                or not math.isclose(e["u2"]["price"], b["price"])):
                            continue
                        sig = max(known, r["confirm"], e["confirm"])
                        if ok(e, sig) and (r["invalid"] is None or r["invalid"] > sig) and (best is None or (sig, -K.m) < best[0]):
                            best = ((sig, -K.m), K, e)
                if not best:
                    continue
                (sig, _), K, e = best
                ev = dict(side=side, m=R.m, prior=None, reset=None, confirm=r["confirm"], invalid=r["invalid"],
                          end=None, double=False, retest=True,
                          u1=dict(start=a["at"], at=a["at"], price=a["price"], power=a["power"], pt=a["pt"],
                                  height=a["height"]),
                          u2=dict(start=b["at"], at=b["at"], price=b["price"], power=b["power"], pt=b["pt"],
                                  height=b["height"]))
                found.append(dict(side=side, L=R, ev=ev, K=K, e2=e, extreme=max(b["at"], e["u2"]["at"]),
                                  pivot=known, sig=sig, retest=True))
        return found

    def retest_point(self, K, wave, col):
        # A multi-hour candle's opening is not necessarily the swing hour.
        t = wave["at"]
        end = K.close_t[K.at(t) + 1]
        i = bisect_right(self.base_t, t - HOUR)
        for row in self.base[i:bisect_left(self.base_t, end)]:
            if row[col] == wave["price"]:
                return dict(wave, at=max(t, row[0]))
        return None

    def retest_signals(self):
        """Align the observed retest with two enclosing non-divergent levels.
        The hourly swing may cover both tests, or confirm the second separately."""
        pivots = {(s, pt): known for s, pt, known in self.swings}
        for K in self.scales:
            for e in K.retests:
                s = -e["side"]
                col = 2 if s > 0 else 3
                a, b = (self.retest_point(K, e[k], col) for k in ("first", "second"))
                if not a or not b:
                    continue
                confirmations = (pivots.get((s, w["at"] // HOUR * HOUR), 0) for w in (a, b))
                pivot = min((t for t in confirmations if t > b["at"]), default=None)
                if not pivot:
                    continue
                test = dict(e, first=a, second=b)
                parents = []
                for L in self.scales:
                    if L.m < NEST[0] * K.m:
                        continue
                    x, y = L.at(a["at"]) + 1, L.at(b["at"]) + 1
                    if x >= y or y >= len(L.bars) or L.bars[x][0] > a["at"] or L.bars[y][0] > b["at"]:
                        continue
                    if L.bars[x][col] != a["price"] or L.bars[y][col] != b["price"]:
                        continue
                    if not s * L.dif[y] >= s * L.dif[x] > 0:
                        continue
                    if any(s * (L.dif[j] - L.dea[j]) <= 0 for j in range(x, y + 1)):
                        continue
                    fading = s * (L.dif[y] - L.dea[y]) < s * (L.dif[x] - L.dea[x])
                    parents.append((L, y, fading))
                for L, y, _ in parents:
                    for B, j, fading in parents:
                        if not (fading and CHILD[0] <= L.m / B.m <= CHILD[1] and NEST[0] <= B.m / K.m <= NEST[1]):
                            continue
                        ready = max(pivot, e["confirm"], B.close_t[j], L.close_t[y])
                        i = bisect_left(L.close_t, ready)
                        if i < len(L.bars):
                            yield dict(side=-s, L=L, B=B, K=K, test=test, extreme=b["at"],
                                       pivot=pivot, sig=L.close_t[i])

    def setups(self):
        """Form 1 windows: a main level's first return to the zero band."""
        out = []
        for m in self.mains:
            M = self.levels[m]
            for z in M.zeros:
                if z["n"] != 1 or z["t"] + 30 * M.span < START:
                    continue
                s, i = z["seg"], z["i"]
                end = z["t"] + 30 * M.span
                for j in range(i + 1, len(M.bars)):
                    if M.seg[j] != s or s * M.dea[j] > M.depart * M.band[j]:
                        end = min(end, M.close_t[j])
                        break
                out.append(dict(M=M, z=z, side=s, begin=max(START, z["t"]), end=end))
        return out

    def pick(self, structs, su):
        M = su["M"]
        c = [st for st in structs if st["side"] == su["side"] and su["begin"] <= st["sig"] < su["end"]
             and not st["ev"]["double"] and CHILD[0] <= M.m / st["L"].m <= CHILD[1]
             and M.on_return_side(st["sig"], su["side"])]
        return min(c, key=lambda st: (st["sig"], -st["L"].m), default=None)

    def veto(self, su, t):
        """An opposite single at the main level or longer vetoes the reaction."""
        M = su["M"]
        for L in sorted(self.levels.values(), key=lambda L: L.m):
            if M.m <= L.m <= 4 * M.m:
                for e in self.events(L, -su["side"], su["z"]["origin"] or 0, t):
                    if not e["double"] and ok(e, t):
                        return L, e
        return None

    def terminal(self, st, M):
        """The level being ended is context, not a third divergence or a zero-return trigger."""
        child = st.get("via", st["L"])
        if not CHILD[0] <= M.m / child.m <= CHILD[1]:
            return None
        if "via" in st and M.m / st["L"].m <= CHILD[1]:
            return None
        i = M.at(st["sig"])
        if i < 0 or not M.rebound[i]:
            return None
        direction, start, _ = M.rebound[i]
        first = st["via_first"] if "via" in st else st["ev"]["u1"]["start"]
        if direction == M.seg[i] == -st["side"] and start <= first:
            return start
        return None

    def transmissions(self, st):
        """A smaller pair can end a direct child, but a timeframe ratio alone cannot."""
        col = 3 if st["side"] > 0 else 2
        price = st["ev"]["u2"]["price"]
        for G in self.levels.values():
            if not CHILD[0] <= G.m / st["L"].m <= CHILD[1]:
                continue
            peak = G.at(st["extreme"]) + 1
            if peak >= len(G.bars) or G.bars[peak][0] > st["extreme"] or G.bars[peak][col] != price:
                continue
            signal = dict(st, sig=max(st["sig"], G.close_t[peak]))
            start = self.terminal(signal, G)
            if not start:
                continue
            i = G.at(signal["sig"])
            if any(st["side"] * (G.bars[k][col] - price) < 0 for k in range(G.at(start) + 1, i + 1)):
                continue
            yield dict(signal, via=G, via_first=G.rebound[i][2], via_start=start)

    def fresh(self, st, used, observations=None):
        """Form 2 while flat: a stage-three termination needs no additional
        return. Otherwise require the first return and a move back to zero."""
        d, t, best, crossed = st["side"], st["sig"], None, None
        for m in reversed(self.mains):
            M = self.levels[m]
            if not CHILD[0] <= m / st["L"].m <= CHILD[1]:
                continue
            phase = self.terminal(st, M)
            if phase:
                if (m, phase) not in used:
                    return M, None, phase
                continue
            if st["ev"]["double"]:
                continue
            i = M.at(t)
            if i < 0:
                continue
            s = M.seg[i]
            if s != -d or abs(M.dea[i]) > APPROACH * M.band[i]:
                continue
            z = M.last_return(t, active=True)
            if not best and z and z["t"] < t and z["n"] == 1 and (m, z["t"]) not in used:
                if s * M.dea[i] > 0:
                    best = (M, z, None)
                else:
                    crossed = crossed or M
        if not best and crossed and observations is not None:
            observations.append((2, crossed, st, "慢线已到轴或轻穿，不能沿用原侧首次归轴做向轴单"))
        return best

    def backing(self, M, d, t, since):
        if not M.on_return_side(t, d):
            return None
        z = M.last_return(t, active=True)
        if z and z["t"] >= since:
            su = dict(M=M, z=z, side=d)
            if not self.veto(su, t):
                return su
        return None

    def relay(self, pos, t):
        """Scan upwards after a reversal. A repeated return may manage an
        existing position, but cannot open a new first-return trade."""
        d, higher, watch = pos["d"], None, None
        sources = (pos["st"].get("via", pos["st"]["L"]).m, pos["M"].m)
        for m in self.mains:
            if m <= pos["active"].m or not any(CHILD[0] <= m / src <= CHILD[1] for src in sources):
                continue
            M = self.levels[m]
            i = M.at(t)
            if i < 0 or M.seg[i] != d:
                continue
            if M.approaching[i]:
                watch = watch or M
                continue
            su = self.backing(M, d, t, pos["follow_since"])
            if su and (t == pos["entry_t"] or su["z"]["t"] == t):
                higher, watch = su, None
        if higher:
            pos["active"] = higher["M"]
            pos["transfers"].append(dict(higher, t=t))
        if t == pos["entry_t"]:
            pos["watch"] = watch

    def hidden_reaction(self, launch, until):
        """Price retests the launch extreme without a corresponding histogram
        cluster on the first-generation chart. Never count this as another unit."""
        L, d = launch["L"], launch["side"]
        extreme = self.stop_level(launch, launch["sig"])
        for (_, start, _), (side, pt, known) in zip(self.swings, self.swings[1:]):
            if known > until:
                break
            if side != -d or start < launch["sig"]:
                continue
            price = self.base[bisect_left(self.base_t, pt)][2 if d < 0 else 3]
            if d * (price - extreme) > EQUAL * extreme:
                continue
            a, b = L.at(start) + 1, L.at(pt) + 1
            if b > L.at(until) or d * L.dea[b] <= 0:
                continue
            if all(d * (L.dif[j] - L.dea[j]) >= 0 for j in range(a, b + 1)):
                return max(known, L.close_t[b])
        return None

    def stage_turn(self, M, st, launch=None):
        """Identify a resumption or termination from the market, not the order book."""
        L, t = st["L"], st["sig"]
        first = st["test"]["first"]["at"]
        if not CHILD[0] <= M.m / L.m <= CHILD[1]:
            return None
        a, i, j = M.at(first), M.at(t), L.at(t)
        if a < 0 or j < 1 or st["side"] * (M.dif[i] - M.dea[i]) >= 0:
            return None
        d = M.seg[i]
        if not d or any(level.seg[k] != d for level in (M, L)
                        for k in range(level.at(first) + 1, level.at(t) + 1)):
            return None
        if st["side"] == -d:
            if d * M.dea[i] <= 0 or d * L.dea[j] <= 0:
                return None
            phase, hidden = M.rebound[i], None
            if phase and phase[0] == d and phase[1] <= first:
                _, leg, since = phase
            elif (launch and launch["M"] is M and launch["L"] is L and launch["side"] == d
                  and launch["sig"] <= first and ok(launch["test"], t)):
                leg, since = launch["sig"], launch["leg"]
                if any(level.seg[k] != d for level in (M, L)
                       for k in range(level.at(leg), level.at(first) + 1)):
                    return None
                hidden = self.hidden_reaction(launch, first)
                if not hidden or self.stop_time(d, self.stop_level(launch, leg), leg, t):
                    return None
            else:
                return None
            for m in self.mains:
                if CHILD[0] <= m / M.m <= CHILD[1]:
                    support = self.backing(self.levels[m], -d, t, since)
                    if support:
                        return dict(st, M=M, turn="end", leg=leg, hidden=hidden, support=support)
            return None

        if not (0 < d * M.dif[i] <= M.band[i] and 0 < -d * L.dea[j] < -d * L.dif[j] <= L.band[j]
                and d * (L.dif[j] - L.dea[j]) > d * (L.dif[j-1] - L.dea[j-1])):
            return None
        # Only the excursion preceding the first test, never an older segment.
        while a >= 0 and M.seg[a] == d and 0 < d * M.dif[a] <= M.band[a]:
            a -= 1
        if a < 0 or M.seg[a] != d or d * M.dif[a] <= M.band[a]:
            return None
        last_outside = M.close_t[a]
        while a > 0 and M.seg[a-1] == d and d * M.dif[a-1] > M.band[a-1]:
            a -= 1
        for m in reversed(self.mains):
            if L.m < m < M.m:
                R = self.levels[m]
                k = R.at(t)
                if (k >= 0 and R.seg[k] == d and 0 <= d * R.dea[k] <= R.band[k]
                        and 0 < -d * R.dif[k] <= R.band[k]):
                    return dict(st, M=M, turn="start", leg=M.bars[a][0], last_outside=last_outside, reaction=R)
        return None

    def stage_signals(self):
        launches = {}
        for st in sorted(self.retest_signals(), key=lambda x: (x["sig"], -x["B"].m, -x["K"].m)):
            if not ok(st["test"], st["sig"]):
                continue
            for m in self.mains:
                key = (m, st["L"])
                previous = launches.get(key)
                turn = self.stage_turn(self.levels[m], st, previous)
                if not turn:
                    continue
                if turn["turn"] == "start":
                    if previous and previous["sig"] == turn["sig"]:
                        continue
                    launches[key] = turn
                yield turn

    def stop_level(self, st, t):
        if "test" in st:
            start, extreme = st["test"]["first"]["at"], st["test"]["first"]["price"]
        else:
            start, extreme = st["ev"]["u2"]["start"], st["ev"]["u2"]["price"]
        rows = self.base[bisect_left(self.base_t, start) : bisect_left(self.base_t, t)]
        if st["side"] > 0:
            return min([extreme, *(r[3] for r in rows)])
        return max([extreme, *(r[2] for r in rows)])

    def stop_time(self, d, level, t0, t1):
        i = bisect_left(self.base_t, t0)
        while i < len(self.base) and (t1 is None or self.base[i][0] + HOUR <= t1):
            if d * (self.base[i][4] - level) < 0:
                return self.base[i][0] + HOUR
            i += 1
        return None

    def settle(self, pos, t, code, why, st=None):
        tf, px = self.fill(t) if t else (None, None)
        if tf is None:
            pos.update(exit_t=None, exit=None, mark=self.base[-1][4], why=why if not t else f"{why} · 等待开盘",
                       exit_kind="pending" if t else "open")
        else:
            pos.update(exit_t=tf, exit=px, why=why, exit_kind=code, exit_st=st)
        pos["exit_signal"] = t
        value = px if tf is not None else pos["mark"]
        pos["pct"] = (value / pos["entry"] - 1) * 100 * pos["d"]

    def close_beyond(self, L, d, level, t0, t1):
        """First close of L after t0, and no later than t1, beyond the stop level."""
        i = bisect_right(L.close_t, t0)
        while i < len(L.bars) and (t1 is None or L.close_t[i] <= t1):
            if d * (L.bars[i][4] - level) < 0:
                return L.close_t[i]
            i += 1
        return None

    def adequate(self, M, L):
        """Only a first generation within 1/2..1/8 of the managed level can end it."""
        return CHILD[0] <= M.m / L.m <= REVERSE

    def too_small(self, M, L):
        need = min((m for m in self.levels if m < M.m and M.m / m <= REVERSE), default=M.m)
        return f"{label(L.m)} 不足以反转 {label(M.m)}（至少 {label(need)}）"

    def at_extreme(self, pos, st):
        """The structure's extreme is the held move's actual high or low so far."""
        d, col = pos["d"], 2 if pos["d"] > 0 else 3
        a, b = bisect_left(self.base_t, pos["entry_t"]), bisect_right(self.base_t, st["sig"] - HOUR)
        return a < b and math.isclose(max(d * r[col] for r in self.base[a:b]), d * st["ev"]["u2"]["price"])

    def ends_move(self, pos, st):
        """An ordinary reversal must end the held move, not a local retracement."""
        M, d, since = pos["active"], pos["d"], pos["entry_t"]
        i = M.at(st["extreme"])
        if st["ev"]["u1"]["start"] < since or i < 0 or M.close_t[i] <= since:
            return False
        if d * M.dif[i] <= 0 or d * M.dea[i] <= 0:
            return False
        col = 2 if d > 0 else 3
        a, b = bisect_left(self.base_t, since), bisect_right(self.base_t, st["sig"] - HOUR)
        return a < b and math.isclose(max(d * r[col] for r in self.base[a:b]), d * st["ev"]["u2"]["price"])

    def chain(self, structs, entries, observations=None):
        """Core orders confirmed on >=12h levels, plus at most one partial hedge
        against a smaller counter structure. A hedge never ends the core."""
        trades, hedges, pos, hedge, used, paused = [], [], None, None, set(), None
        twelve = self.levels[CORE]

        def wick(st):
            return st["side"], st["extreme"] // HOUR

        def end_hedge(t, code, why):
            nonlocal hedge
            self.settle(hedge, t, code, why)
            hedges.append(hedge)
            hedge = None

        def close(t, code, why, st=None):
            nonlocal pos, paused
            if st:
                # A different level may have described the same reversal at the same instant.
                key = wick(st)
                if key in pos["inside"] and pos["inside"][key]["t"] == st["sig"] // MIN:
                    del pos["inside"][key]
            self.settle(pos, t, code, why, st)
            trades.append(pos)
            if code in ("price", "dif"):
                # A stopped core is re-entered on the next confirmation, not abandoned.
                paused = dict(M=pos["active"], d=pos["d"], id=pos["id"], form=pos["form"], z=pos["z"],
                              phase=pos["phase"], until=t + 6 * pos["active"].span)
            if hedge and t:
                end_hedge(t, "core", "核心单离场，对冲同步平仓")
            pos = None

        def enter(st, form, M, z=None, phase=None, *, fresh=False, follow_since=None, again=None):
            nonlocal pos, paused
            tf, px = self.fill(st["sig"])
            if tf is None:
                return
            pos = dict(id=f"{self.name}-{tf // MIN}", st=st, form=form, M=M, z=z, phase=phase,
                       fresh=fresh, d=st["side"], signal=st["sig"], entry_t=tf,
                       entry=px, stop=self.stop_level(st, tf), active=M, transfers=[], inside={},
                       follow_since=follow_since, again=again, rolls=[], checked=tf)
            paused = None
            if form == 2 and (phase or z):
                used.add((M.m, phase or z["t"]))
            if "turn" in st:
                used.add((M.m, st["turn"], st["leg"]))
            if "support" in st:
                pos["active"] = st["support"]["M"]
                pos["transfers"].append(dict(st["support"], t=tf))
            elif follow_since is not None:
                self.relay(pos, tf)
            j = M.at(tf)
            pos["target"] = form == 2 and not pos["transfers"] and j >= 0 and M.seg[j] == -st["side"]

        def open_hedge(st):
            nonlocal hedge
            tf, px = self.fill(st["sig"])
            if tf is None or (st["ev"]["end"] and st["ev"]["end"] <= tf) or not (ok(st["ev"], tf) and ok(st["e2"], tf)):
                return False
            hedge = dict(id=f"{self.name}-H-{tf // MIN}", st=st, form=3, M=pos["active"], active=pos["active"],
                         z=None, phase=None, fresh=False, parent=pos["id"], d=st["side"], signal=st["sig"],
                         entry_t=tf, entry=px, stop=self.stop_level(st, tf), transfers=[], inside={},
                         follow_since=None, again=None, rolls=[], target=False)
            return True

        def observe(st, why):
            # Several durations can describe the same wick. Keep the first confirmed pair.
            turn = st.get("turn")
            pos["inside"].setdefault(wick(st), {
                "t": st["sig"] // MIN, "side": "多" if st["side"] > 0 else "空",
                "path": path(st["M"], st) if turn else f"{label(st['L'].m)} → {label(st['K'].m)}",
                "turn": turn, "why": why,
            })

        def core_exit(t):
            out = []
            hit = self.close_beyond(twelve, pos["d"], pos["stop"], pos["checked"], t)
            if hit:
                out.append((hit, "price", "12h 收盘跌破结构低点" if pos["d"] > 0 else "12h 收盘突破结构高点"))
            test = pos["st"].get("test")
            inv = (test or pos["st"]["ev"])["invalid"]
            if inv and pos["signal"] < inv <= t:
                out.append((inv, "dif", "复测动能衰减失效" if test else "单间 DIF 背离失效"))
            if pos["target"] and not pos["transfers"]:
                M = pos["M"]
                for k in range(M.at(pos["entry_t"]) + 1, M.at(t) + 1):
                    if M.seg[k] == pos["d"]:
                        out.append((M.close_t[k], "target", "主级别顺向有效穿轴"))
                        break
            return min(out, key=lambda event: event[0], default=None)

        def hedge_exit(t):
            st, out = hedge["st"], []
            hit = self.stop_time(hedge["d"], hedge["stop"], hedge["entry_t"], t)
            if hit:
                out.append((hit, "price", "收盘跌破结构低点" if hedge["d"] > 0 else "收盘突破结构高点"))
            for key, why in (("ev", "单间 DIF 背离失效"), ("e2", "嵌套 DIF 背离失效")):
                inv = st[key]["invalid"]
                if inv and hedge["signal"] < inv <= t:
                    out.append((inv, "dif", why))
            end = st["ev"]["end"]
            if end and hedge["entry_t"] < end <= t:
                out.append((end, "target", f"{label(st['L'].m)} 单间 DIF 回轴"))
            return min(out, key=lambda event: event[0], default=None)

        def check(t):
            core = core_exit(t) if pos else None
            own = hedge_exit(t) if hedge else None
            if own and (not core or own[0] < core[0]):
                end_hedge(*own)
            if core:
                close(*core)
            elif pos:
                pos["checked"] = max(pos["checked"], t)

        def roll(st):
            """A same-direction structure at a further extreme re-confirms the core."""
            tf = self.fill(st["sig"])[0]
            level = tf and self.stop_level(st, tf)
            if not tf or pos["d"] * (pos["stop"] - level) <= 0:
                return False
            pos["rolls"].append(dict(t=tf, st=st, stop=level, before=pos["stop"]))
            pos["stop"] = level
            return True

        def priority(st):
            su = entries.get(id(st))
            if "test" in st:
                return (3, -st["M"].m, -st["L"].m, -st["B"].m, -st["K"].m)
            if su and (not pos or su["M"].m > pos["active"].m):
                return (0, -su["M"].m, -st["L"].m, -st["K"].m)
            phase = pos and self.terminal(st, pos["active"])
            return (1 if phase else 2, -st["L"].m, -st["K"].m)

        def reverse(st, why, M=None, phase=None, f=None, su=None):
            since = pos["entry_t"]
            action = "平空做多" if st["side"] > 0 else "平多做空"
            close(st["sig"], "takeover" if su else "reverse", f"{why} · {action}", st)
            if su:
                enter(st, 1, su["M"], su["z"], follow_since=since)
            elif f:
                enter(st, 2, *f, follow_since=since)
            else:
                enter(st, 2, M, phase=phase, follow_since=since)

        end = self.base_t[-1] + HOUR
        timeline = {z["t"]: [] for m in self.mains for z in self.levels[m].zeros if START <= z["t"] <= end}
        for st in structs:
            if st["sig"] <= end:
                tf = self.fill(st["sig"])[0] or st["sig"]
                evidence = (st["test"],) if "test" in st else (st["ev"], st["e2"])
                if all(ok(e, tf) for e in evidence):
                    timeline.setdefault(tf, []).append(st)
        for t, signals in sorted(timeline.items()):
            check(t)
            if pos and pos["follow_since"] is not None:
                self.relay(pos, t)
            for st in sorted(signals, key=priority):
                if pos and (pos["entry_t"] == t or st["extreme"] < pos["entry_t"]):
                    continue
                if not pos and trades and (not trades[-1]["exit_t"] or st["sig"] <= trades[-1]["exit_t"]):
                    continue
                if "turn" in st:
                    M = st["M"]
                    if (M.m, st["turn"], st["leg"]) in used:
                        continue
                    if pos is None:
                        enter(st, 2, M, fresh=True, follow_since=st["leg"])
                    elif st["side"] == pos["d"]:
                        observe(st, "已有同向仓位，不重复开仓")
                    elif M not in (pos["M"], pos["active"]) and not self.adequate(pos["active"], M):
                        observe(st, "复测不在原级别或当前管理级别内")
                    elif (M not in (pos["M"], pos["active"]) and st["turn"] == "start"
                          and pos["form"] != 1 and pos["st"].get("turn") != "start"):
                        # A reaction ending only closes a core that is itself a reaction;
                        # a core entered at a nested top or bottom needs an opposite one.
                        up = pos["d"] > 0
                        observe(st, f"核心单在两层{'底部' if up else '顶部'}入场，{label(M.m)} {'反弹' if up else '反抽'}结束"
                                    f"不够反手，需反向两层{'顶部' if up else '底部'}")
                    elif st["test"]["first"]["at"] < pos["entry_t"]:
                        observe(st, "初测早于本单入场")
                    elif st["turn"] == "start" and st["last_outside"] <= pos["entry_t"]:
                        observe(st, "入场后未确认原方向离轴")
                    else:
                        if st["turn"] == "start":
                            why = f"{label(M.m)} {'反弹' if pos['d'] > 0 else '反抽'}结束，阶段三启动"
                        else:
                            why = f"{label(st['L'].m)} 终结 {label(M.m)} · {label(st['support']['M'].m)} 归轴"
                        reverse(st, why, M)
                    continue
                if "via" in st and (not pos or st["side"] == pos["d"] or st["via_first"] < pos["entry_t"]
                                    or not self.terminal(st, pos["active"])):
                    continue
                su = entries.get(id(st))
                if pos is None:
                    if su:
                        enter(st, 1, su["M"], su["z"])
                    elif (paused and st["side"] == paused["d"] and st["sig"] <= paused["until"]
                          and not st["ev"]["double"] and CHILD[0] <= paused["M"].m / st["L"].m <= CHILD[1]):
                        enter(st, paused["form"], paused["M"], paused["z"], paused["phase"], again=paused["id"])
                    elif f := self.fresh(st, used, observations):
                        enter(st, 2, *f, fresh=True)
                    continue
                active = pos["active"]
                larger = su and su["M"].m > active.m
                if st["side"] == pos["d"]:
                    if larger:
                        pos["active"] = su["M"]
                        pos["transfers"].append(dict(su, t=t, st=st))
                    elif CHILD[0] <= active.m / st["L"].m <= CHILD[1] and not st["ev"]["double"] and roll(st):
                        observe(st, f"同向确认，止损移到新极值 {pos['stop']:g}")
                    else:
                        observe(st, "已有同向仓位，不重复开仓")
                    continue
                lv = st.get("via", st["L"])
                phase = self.terminal(st, active)
                upper = None
                if not phase:
                    # Ending the stage three of a larger main is always enough for this core.
                    for m in reversed(self.mains):
                        if m > active.m and (p := self.terminal(st, self.levels[m])) and self.at_extreme(pos, st):
                            upper = (self.levels[m], p)
                            break
                why, hedgeable = None, True
                if not larger and not upper:
                    # Ending a stage three may use any direct child; otherwise a core
                    # needs at least its 次3 (4D needs a 12h bottom).
                    if active.m / lv.m > (CHILD[1] if phase else REVERSE):
                        why = self.too_small(active, lv)
                    elif st.get("forming") and not phase:
                        why = f"{label(st['L'].m)} 背离尚在形成，未终结不小于 {label(active.m)} 的阶段三，不反转核心单"
                    elif not phase:
                        # In stage three any direct child can end the move, even if the
                        # preceding trade used a larger child for its own entry.
                        if st["ev"]["double"] or st["L"].m < pos["st"]["L"].m / 2:
                            why = "外层仅为近双顶底" if st["ev"]["double"] else "未到阶段三，单间不足进场单间的一半"
                        elif not self.ends_move(pos, st):
                            why = "未确认原仓走势在此终结"
                if why:
                    if (hedgeable and hedge is None and "via" not in st and not st.get("retest") and not st["ev"]["double"]
                            and st["ev"]["u1"]["start"] >= pos["entry_t"] and open_hedge(st)):
                        why += "，开对冲单"
                    observe(st, why)
                    continue
                if larger:
                    reverse(st, "上级反向归轴", su=su)
                    continue
                if upper:
                    reverse(st, f"{label(lv.m)} 终结 {label(upper[0].m)} 阶段三", *upper)
                    continue
                why = f"{label(active.m)} {'上涨' if pos['d'] > 0 else '下跌'}终结"
                if "via" in st:
                    why = f"{label(st['via'].m)} 内两层终结 {label(active.m)}"
                if phase:
                    reverse(st, why, active, phase)
                    continue
                f = self.fresh(st, used)
                if f and f[0].m >= active.m:
                    reverse(st, why, f=f)
                else:
                    m = next(m for m in self.mains if m >= active.m and CHILD[0] <= m / st["L"].m <= CHILD[1])
                    reverse(st, why, self.levels[m])
        check(end)
        if pos:
            close(None, "open", "持仓中 · 尚未触发")
        if hedge:
            end_hedge(None, "open", "对冲持仓中 · 尚未触发")
        for t in trades:
            if t["st"].get("turn") == "start":
                t["hidden"] = self.hidden_reaction(t["st"], t["exit_signal"] or end)
        self.hedges = hedges
        return trades

    def run(self, structs, observations=None):
        entries, skipped = {}, []
        for su in self.setups():
            st = self.pick(structs, su)
            if st is None:
                skipped.append(dict(su, why="none"))
                continue
            v = self.veto(su, st["sig"])
            if v:
                skipped.append(dict(su, why="veto", st=st, veto=v))
                continue
            if id(st) not in entries or entries[id(st)]["M"].m < su["M"].m:
                entries[id(st)] = su
        candidates = [st for st in structs if st["sig"] >= START]
        candidates += [via for st in structs for via in self.transmissions(st) if via["sig"] >= START]
        candidates += [st for st in self.forming_catalog() + self.retest_catalog() if st["sig"] >= START]
        candidates.extend(st for st in self.stage_signals() if st["sig"] >= START)
        trades = self.chain(candidates, entries, observations)
        return trades, sorted((su for su in skipped if su["z"]["t"] >= START), key=lambda s: s["z"]["t"])


def unit_count(event, since):
    """Display the last three only when all three belong to this enclosing move."""
    prior = event.get("prior")
    return 3 if prior and prior["start"] >= since else 2


def build_btc():
    h1, m15 = load_btc()
    levels = {}
    for m in MINUTE_LEVELS:
        levels[m] = Level(m, epoch_bars(m15, 15 * MIN, m))
    for m in (60, 120, 180, 240, 360, 480, 720, 960, 1080, 1440, 1920, 2880, 4320, 5760, 8640, 11520):
        levels[m] = Level(m, epoch_bars(h1, HOUR, m))
    levels[WEEK] = Level(WEEK, week_bars(h1))
    return Market("BTC", h1, levels)


def build_nq():
    h1, d1, sources = load_nq()
    hours = session_bars(h1, 60)
    levels = {60: Level(60, hours)}
    for m in (120, 180, 240, 360, 480, 720, 960, 1080):
        levels[m] = Level(m, session_bars(hours, m))
    for k in (1, 2, 3, 4, 6, 8):
        levels[1440 * k] = Level(1440 * k, day_bars(d1, k))
    levels[WEEK] = Level(WEEK, week_bars(d1, futures=True))
    feeds = [Level(m, session_bars(rows, m, 15 * MIN)) for rows in sources for m in MINUTE_LEVELS]
    return Market("NQ", hours, levels, feeds)


# ---------------------------------------------------------------- report

def panel(L, role, lo, hi, focus, kind="DEA", peaks=()):
    def value(i):
        if kind == "柱":
            return round(2 * (L.dif[i] - L.dea[i]), 4)
        return round(L.dif[i] if kind == "DIF" else L.dea[i], 4)

    a, b = max(0, L.at(lo)), L.at(hi) + 1
    indices = set(range(a, b, max(1, (b - a) // 700)))
    marks = []
    for text, t in peaks:
        # The wave stores the opening timestamp. The plotted sample is known at close.
        i = L.at(t) + 1
        if a <= i < b and L.bars[i][0] <= t:
            indices.add(i)
            marks.append({"t": L.close_t[i] // MIN, "v": value(i), "txt": text})
    i = L.at(focus)
    indices.update(j for j in (i, i + 1, b - 1) if a <= j < b)
    pts = []
    for j in sorted(indices):
        point = [L.close_t[j] // MIN, value(j)]
        if kind == "DEA":
            point.append(round(L.band[j], 4))
        pts.append(point)
    # Seed the four Vela charts with the exact review buckets, including MACD warm-up.
    bars = []
    for j in range(max(0, i - 512), min(len(L.bars), i + 98)):
        t, o, h, l, c, _ = L.bars[j]
        if not 0 < l <= min(o, c) <= max(o, c) <= h:
            # Old futures settlements can fall outside the quoted range. Never invent a wick.
            issue = f"{label(L.m)} {utc(t)} 开收盘越出高低价区间"
            if j >= min(a, i - 256):
                raise ValueError(issue)
            warnings.warn(f"{issue}，四图仅使用其后的连续行情预热")
            bars.clear()
            continue
        bars.append([t // MIN, o, h, l, c])
    packed = gzip.compress(json.dumps(bars, separators=(",", ":")).encode(), mtime=0)
    return {"lv": label(L.m), "role": role, "kind": kind, "pts": pts, "marks": marks,
            "ohlc": base64.b64encode(packed).decode()}


def frame(mk, M, st, focus, *, extra=None, role="次级", entry=False, main_role=None, hidden=False, zero=None):
    L, K = (mk.display_level(st[k], focus) for k in ("L", "K"))
    test = st.get("test")
    if test:
        extra = mk.display_level(st["B"], focus)
    elif not extra or extra in (M, L, K):
        target = math.sqrt(M.m * L.m)
        candidates = [p for p in mk.levels.values() if p not in (M, L, K)]
        extra = min(candidates, key=lambda p: abs(math.log(p.m / target)))
        role = "次级" if role != "执行" and L.m < extra.m < M.m else "参照"
    width = max(8 * max(M.span, extra.span), 32 * L.span)
    if entry:
        first = test["first"]["at"] if test else st.get("via_first", st["ev"]["u1"]["start"])
        if st.get("outer") == 3:
            first = st["ev"]["prior"]["start"]
        width = max(width, int(1.2 * (focus - first)))
    lo, hi = focus - width, min(mk.base_t[-1] + HOUR, focus + width // 3)
    if zero:
        lo = min(lo, zero["t"] - 2 * M.span)
    a, b = bisect_left(mk.base_t, lo - HOUR), bisect_right(mk.base_t, hi - HOUR)
    indices = set(range(a, b, max(1, (b - a) // 700)))
    indices.update(j for j in (bisect_right(mk.base_t, focus - HOUR) - 1, b - 1) if a <= j < b)
    peaks = [("归轴", M.bars[zero["i"]][0])] if zero else ()
    stack = [panel(M, main_role or ("主级别" if entry else "管理"), lo, hi, focus, peaks=peaks)]
    if test:
        start = st["turn"] == "start"
        stack.extend([
            panel(L, "隐形再抽" if hidden else "轻穿" if start else "第一代", lo, hi, focus,
                  "柱" if hidden else "DEA" if start else "DIF"),
            panel(extra, "非背离", lo, hi, focus, "DIF", [("初测", test["first"]["at"]), ("复测", test["second"]["at"])]),
            panel(K, "分立衰减", lo, hi, focus, "柱", [("前堆", test["first"]["pt"]), ("后堆", test["second"]["pt"])]),
        ])
    else:
        via = extra is st.get("via")

        def peaks(event, count):
            keys = ("prior", "u1", "u2") if count == 3 else ("u1", "u2")
            return [(f"U{i}", event[key]["pt"]) for i, key in enumerate(keys, 1)]

        stack.extend([
            panel(extra, role, lo, hi, focus, "DIF" if via else "DEA",
                  [("再离轴", st["via_start"])] if via else ()),
            panel(L, "单间" if entry else "原单间", lo, hi, focus, "DIF",
                  peaks(st["ev"], st.get("outer"))),
            panel(K, "嵌套" if entry else "原嵌套", lo, hi, focus, "DIF",
                  peaks(st["e2"], st.get("inner"))),
        ])
    return {"price": [[(mk.base_t[i] + HOUR) // MIN, mk.base[i][4]] for i in sorted(indices)], "stack": stack}


def entry_frame(mk, t):
    if t["form"] == 3:
        return frame(mk, t["M"], t["st"], t["entry_t"], extra=mk.levels[60], role="执行", entry=True,
                     main_role="核心级别")
    if "via" in t["st"]:
        return frame(mk, t["M"], t["st"], t["entry_t"], extra=t["st"]["via"], role="第一代",
                     entry=True, main_role="终结级别")
    if t["phase"]:
        return frame(mk, t["M"], t["st"], t["entry_t"], extra=mk.levels[60], role="执行", entry=True, main_role="终结级别")
    if "turn" in t["st"]:
        return frame(mk, t["M"], t["st"], t["entry_t"], entry=True, main_role="阶段三")
    return frame(mk, t["M"], t["st"], t["entry_t"], extra=t.get("watch"), role="上级观察", entry=True,
                 zero=t["z"])


def path(M, st):
    return " → ".join([label(M.m), *(label(st[k].m) for k in ("via", "L", "B", "K") if k in st)])


def slow_position(M, t):
    i = M.at(t)
    if i < 0:
        raise ValueError(f"{label(M.m)} 缺少已收盘的慢线")
    if M.dea[i] == 0:
        return "触轴"
    if M.seg[i] * M.dea[i] < 0:
        return "带内轻穿，未有效换段"
    side = "水上" if M.dea[i] > 0 else "水下"
    if M.approaching[i]:
        return side + "靠近"
    return side + ("带内" if abs(M.dea[i]) <= M.band[i] else "带外")


def card(mk, t, following=None):
    st, M = t["st"], t["M"]
    up = t["d"] > 0
    main, outer, inner = label(M.m), label(st["L"].m), label(st["K"].m)
    turn = st.get("turn")
    hedge = t["form"] == 3
    act = t["active"]
    need = label(min((m for m in mk.levels if m < act.m and act.m / m <= REVERSE), default=act.m))
    div, double = ("底背离", "近双底") if up else ("顶背离", "近双顶")
    flip = "平多做空" if up else "平空做多"
    exit_rule = (f"{label(act.m)} 的反向两层结构（单间至少 {need}，即次3）或上级反向形态一，{flip}；"
                 f"更小级别的反向结构只开对冲单，核心单不动")
    invalid = f"12h 收盘{'跌破结构低点' if up else '突破结构高点'} {t['stop']:g}"

    def layers():
        ev, e2 = st["ev"], st["e2"]
        if st.get("forming"):
            ratio = round(100 * ev["u2"]["power"] / ev["u1"]["power"])
            first = f"{outer} U2 尚未走完：价格越过 U1、DIF 只有 U1 的 {ratio}%（大级别幸运点）"
        elif st.get("retest"):
            first = f"{outer} 同圈复测 {ev['u1']['price']:g} → {ev['u2']['price']:g}，柱峰缩小"
        else:
            first = f"{outer} {double if ev['double'] else div}"
        return f"{first}，U2 内 {inner} 两圈{double if e2['double'] else div}（小级别理性点）"

    if hedge:
        core = label(act.m)
        form = "对冲单 · " + ("短多" if up else "短空")
        entry_rule = f"核心单 {ticket(t['parent'])} 持仓中，{outer} 不足以反转 {core}（至少 {need}） · {layers()}"
        exit_rule = f"{outer} 单间 DIF 回轴即平；核心单离场时同步平仓；不反手、不改核心单"
        invalid = f"小时收盘{'跌破结构低点' if up else '突破结构高点'} {t['stop']:g}，或任一层 DIF 失效"
    elif turn:
        mid = label(st["B"].m)
        reaction = "反弹" if up else "反抽"
        backing = "归轴支撑" if up else "归轴压力"
        if turn == "start":
            form = "形态二 · 阶段三启动"
            trigger = f"{main} {'反抽' if up else '反弹'}结束 · {label(st['reaction'].m)} {reaction} · {outer} 轻穿"
        else:
            form = "形态二 · 第一代终结"
            context = "隐形再抽" if st["hidden"] else f"{main} 再离轴"
            trigger = f"{label(st['support']['M'].m)} {backing} · {context} · {outer} 非背离"
        entry_rule = f"{trigger} · {mid} 柱缩，{inner} 分立衰减"
        invalid += f"，或 {inner} 复测衰减失效"
    else:
        if t["form"] == 1:
            form = "形态一 · " + ("水上反弹" if up else "水下反抽")
            trigger = "首次归轴见支撑" if up else "首次归轴遇压力"
        elif "via" in st:
            form = "形态二 · 第一代传递"
            trigger = f"终结 {main} · {label(st['via'].m)} 第二圈内"
        elif t["phase"]:
            form, trigger = "形态二 · 纯两层嵌套", f"终结 {main} 阶段三，不叠加归轴"
        elif t["fresh"]:
            form, trigger = "形态二 · 内部背离", "首次归轴后反向"
        else:
            form = "形态二 · 走势终结反手"
            trigger = f"{main} " + ("下跌终结，平空做多" if up else "上涨终结，平多做空")
        entry_rule = f"{trigger} · {layers()}"
        invalid += "，或单间 DIF 失效"
    if t.get("again"):
        form += " · 止损后重新入场"
        entry_rule = f"原单 {ticket(t['again'])} 止损后，同向结构再次确认 · " + entry_rule
    if t["target"]:
        exit_rule += "；未接管时主级别顺向有效穿轴则平仓"
    if not hedge:
        invalid += f"；止损后 6 根 {label(act.m)} K 线内出现同向结构则重新入场"
    end = t["exit_t"] or mk.base_t[-1] + HOUR
    if t.get("exit_st"):
        if (not following or following["st"] is not t["exit_st"] or following["entry_t"] != end
                or following["entry"] != t["exit"] or following["d"] != -t["d"]
                or following["signal"] != t["exit_signal"]):
            raise ValueError("反手成交与离场结构不一致")
        result = entry_frame(mk, following)
    else:
        execution = mk.levels[60] if t["exit_kind"] == "price" else None
        result = frame(mk, act, st, end, extra=execution, role="执行", main_role="核心级别" if hedge else None)
    if t["exit_t"]:
        exit_line = f"{utc(t['exit_t'])} 开盘 {t['exit']:g} · {t['why']}"
    elif t["exit_kind"] == "pending":
        exit_line = f"{utc(t['exit_signal'])} 已触发，等待下一开盘 · 最新收盘 {t['mark']:g}"
    else:
        exit_line = f"持仓中 · 最新收盘 {t['mark']:g}"
    out = {
        "id": t["id"], "market": mk.name, "kind": t["form"], "side": "多" if up else "空",
        "path": path(M, st), "main": main, "form": form, "management": label(act.m),
        "phase": "hedge" if hedge else "via" if "via" in st else "pure" if t["phase"] else turn,
        "extreme": st["extreme"] // MIN, "retest": bool(st.get("retest")),
        "start": (st["test"]["first"]["at"] if turn else st["ev"]["u1" if st.get("retest") else "u2"]["start"]) // MIN,
        "entry_rule": entry_rule, "exit_rule": exit_rule, "invalid_rule": invalid,
        "entry_line": f"{utc(t['entry_t'])} 开盘 {t['entry']:g} · 信号确认 {utc(t['signal'])}",
        "exit_line": exit_line,
        "slow": slow_position(M, t["signal"]), "return_t": t["z"]["t"] // MIN if t["z"] else None,
        "entry_t": t["entry_t"] // MIN, "exit_t": end // MIN if t["exit_t"] else None,
        "mark_t": None if t["exit_t"] else end // MIN, "mark": t.get("mark"),
        "signal": t["signal"] // MIN, "exit_signal": t["exit_signal"] // MIN if t["exit_signal"] else None,
        "entry": t["entry"], "exit": t["exit"], "exit_kind": t["exit_kind"],
        "stop": t["stop"], "pct": t["pct"], "reason": t["why"], "open": t["exit_t"] is None,
        "inside": list(t["inside"].values()), "again_id": t.get("again"),
        "rolls": [{"t": r["t"] // MIN, "stop": r["stop"], "before": r["before"],
                   "path": f"{label(r['st']['L'].m)} → {label(r['st']['K'].m)}"} for r in t.get("rolls", ())],
        **entry_frame(mk, t), "exit_stack": result["stack"], "exit_price": result["price"], "transfers": [],
    }
    if hedge:
        out["parent_id"] = t["parent"]
    if t.get("exit_st"):
        out["exit_path"] = path(following["M"], following["st"])
        out["reverse_id"] = following["id"]
    if "via" in st:
        out["via_start"] = st["via_start"] // MIN
    if "reaction" in st:
        R = st["reaction"]
        out["reaction"] = dict(lv=label(R.m), label=reaction,
                               **frame(mk, R, st, t["entry_t"], entry=True, main_role=reaction))
    if t.get("hidden"):
        out["hidden"] = dict(t=t["hidden"] // MIN, **frame(mk, M, st, t["hidden"], main_role="阶段三", hidden=True))
    prev = M
    for p in t["transfers"]:
        out["transfers"].append({
            "lv": label(p["M"].m), "t": p["t"] // MIN, "return_t": p["z"]["t"] // MIN, "n": p["z"]["n"],
            "slow": slow_position(p["M"], p["t"]),
            **frame(mk, p["M"], p.get("st", st), p["t"], extra=prev, role="传递", entry="st" in p,
                    main_role=backing if turn == "end" and p["t"] == t["entry_t"] else None, zero=p["z"]),
        })
        prev = p["M"]
    return out


def skip_card(mk, su):
    M, s = su["M"], su["side"]
    where = "水上首次归轴" if s > 0 else "水下首次归轴"
    if su["why"] == "veto":
        L, e = su["veto"]
        st = su["st"]
        why = f"{where} · {label(L.m)} 反向{'顶' if e['side'] < 0 else '底'}背离否决"
        p = path(M, st)
    else:
        bare = sorted({L.m for L in mk.single_levels() if CHILD[0] <= M.m / L.m <= CHILD[1]
                       and mk.events(L, s, su["begin"], su["end"] - 1)}, reverse=True)
        why = where + " · " + ("未通过同一拐点、U2 嵌套或外层破位核验" if bare else "未确认单间")
        p = f"{label(M.m)} → " + (" / ".join(map(label, bare)) if bare else "无单间")
    return {"market": mk.name, "side": "多" if s > 0 else "空", "signal": utc(su["z"]["t"])[:10], "path": p, "why": why}


def inspect_cycles(mk, structs, main, outer, inner):
    """Review-only lens on the latest confirmed pivot. Never feeds either account."""
    if not mk.swings or main not in mk.levels:
        return None
    s, pt, t = mk.swings[-1]
    M = mk.levels[main]
    i = M.at(t)
    phase = M.rebound[i] if i >= 0 else None
    z = M.reaction_return(t)
    if not phase or phase[0] != s or not z:
        return None
    levels = {L.m: L for L in mk.scales if L.bars and L.bars[0][0] <= phase[1] and L.close_t[-1] >= t}
    if outer not in levels or inner not in levels:
        return None
    L, K = levels[outer], levels[inner]
    waves = [u for u in L.units[s] if phase[1] <= u["start"] < pt + HOUR and u["known"] <= t]
    if not waves or (waves[-1]["end"] and waves[-1]["end"] <= pt):
        return None
    last = waves[-1]["start"]
    overlaps = [u for u in K.units[s] if u["known"] <= t and (not u["end"] or u["end"] > last)]
    contained = [u for u in overlaps if u["start"] >= last]
    confirmed = any(st["L"] is L and st["K"] is K and st["side"] == -s and st["sig"] <= t
                    and st["ev"]["u1"]["start"] >= phase[1]
                    and st["extreme"] // HOUR == pt // HOUR and st["ev"]["u2"]["start"] == last for st in structs)
    lo, hi = phase[1] - 4 * M.span, min(mk.base_t[-1] + HOUR, t + M.span)
    stack = [panel(M, "阶段三", lo, hi, t, peaks=[("归轴", M.bars[z["i"]][0]), ("再起", phase[1])]),
             panel(mk.levels[60], "拐点", lo, hi, t),
             panel(L, "离轴观察", lo, hi, t, "DIF", [(f"#{j}", u["start"]) for j, u in enumerate(waves, 1)]),
             panel(K, "内部观察", lo, hi, t, "DIF", [("内部" if u["start"] >= last else "跨入", u["start"]) for u in overlaps])]
    return dict(market=mk.name, kind=3, path=f"{label(main)} → {label(outer)} → {label(inner)}", t=t // MIN,
                return_t=z["t"] // MIN, phase_t=phase[1] // MIN,
                direction="下探" if s < 0 else "上冲", outer=len(waves), overlaps=len(overlaps), inside=len(contained),
                confirmed=confirmed, start=last // MIN, stack=stack)


def inspect_slow(mk, kind, M, st, why):
    t = st["sig"]
    z = M.last_return(t) if kind == 2 else None
    phase = M.rebound[M.at(t)] if kind == 3 else None
    return dict(market=mk.name, kind=kind, path=path(M, st), why=why, confirmed=False, t=t // MIN,
                return_t=z["t"] // MIN if z else None, phase_t=phase[1] // MIN if phase else None,
                start=st["ev"]["u2"]["start"] // MIN,
                stack=frame(mk, M, st, t, entry=True, extra=mk.levels[60], role="执行",
                            main_role="慢线核对", zero=z)["stack"])


def main():
    cards, blocked, probes = [], [], {}
    returns = {}
    for mk in (build_btc(), build_nq()):
        structs = mk.catalog()
        observations = []
        trades, skipped = mk.run(structs, observations)
        hedges = mk.hedges
        for i, t in enumerate(trades):
            cards.append(card(mk, t, trades[i + 1] if i + 1 < len(trades) else None))
        cards.extend(card(mk, t) for t in hedges)
        blocked += [skip_card(mk, su) for su in skipped]
        returns[mk.name] = {k: realized_returns(t for t in trades if not k or t["form"] == k) for k in (0, 1, 2)}
        returns[mk.name][3] = realized_returns(hedges)
        if probe := inspect_cycles(mk, structs, 1080, 90, 30):
            probes[mk.name] = probe
        filled = {p["id"] for p in trades + hedges}
        for kind, M, st, why in observations:
            tf, _ = mk.fill(st["sig"])
            if tf is None:
                continue
            key = f"{mk.name}-{tf // MIN}"
            if key not in filled and key not in probes:
                probes[key] = inspect_slow(mk, kind, M, st, why)
    # One timeline across markets; a hedge sorts after the core it protects.
    cards.sort(key=lambda c: (c["entry_t"], c["kind"] == 3, c["market"]))
    meta = {"generated": utc(NOW), "start": utc(START), "returns": returns, "probes": probes}
    html = TEMPLATE.replace("__DATA__", json.dumps({"cards": cards, "blocked": blocked, "meta": meta}, ensure_ascii=False, separators=(",", ":")))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    for c in cards:
        value = c["mark"] if c["open"] else c["exit"]
        print(f"#{c['id']} {c['form']} {c['side']} {c['path']:<22} {utc(c['entry_t'] * MIN)} {c['entry']:>9.0f} → "
              f"{utc((c['exit_t'] or 0) * MIN) or 'open':<16} {value:>9.0f} {c['pct']:+7.2f}%  {c['reason']}")
    for mkt, kind in ((m, k) for m in returns for k in (0, 3)):
        cs = [c for c in cards if c["market"] == mkt and (c["kind"] == 3) == (kind == 3)]
        done = [c for c in cs if not c["open"]]
        rates = returns[mkt][kind]
        realized = (f"简单收益率 {rates['simple']:+.2f}%，滚仓收益率 {rates['compound']:+.2f}%"
                    if done else "暂无已平收益")
        print(f"{mkt} {'对冲' if kind else '核心'}: {len(cs)} 单，平仓 {len(done)}，胜 {sum(c['pct'] > 0 for c in done)}，"
              f"{realized}，浮动 {sum(c['pct'] for c in cs if c['open']):+.2f}%")
    for b in blocked:
        print("未进场", b["market"], b["side"], b["path"], b["signal"], b["why"])


TEMPLATE = (Path(__file__).resolve().parent / "dynamic_review_template.html").read_text(encoding="utf-8")

if __name__ == "__main__":
    main()
