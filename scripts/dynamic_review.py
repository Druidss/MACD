"""Dynamic main-level review for BTC and NQ.

Applies the framework in docs/momentum/README.md and writes
output/momentum/review.html.

Every entry and exit is a two-layer structure: a single-interval divergence at
a first-generation child of the main level, nested by a divergence of the
single level's own child whose two cycles both sit inside the single's U2
wave. Form 1 opens at a main level's first zero-axis return (short under
water, long above water). Each structural exit reverses into form 2. A close
beyond the entry wave's extreme, or a failed single, ends the chain until the
next form 1 setup. All times are UTC milliseconds.
"""

import gzip
import json
import math
import time
import urllib.parse
import urllib.request
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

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

MAINS = (720, 960, 1440, 1920, 2880, 4320, 5760, 11520)
BAND, WIDEN = 0.25, 0.12
DEPART = 1.6  # a DEA must leave the band by this multiple before a return counts
DEPART_SLOW = 1.25  # 3D and longer move less relative to their wider band
UNIT = 1.6  # a reference cycle (U1) must leave the band by this multiple
OPEN = 1.25  # a cycle opens once DIF leaves the band by this multiple
APPROACH = 2.5  # main DEA counts as near zero within this multiple of the band
CHILD = (2, 12)  # single-divergence level inside the main level
NEST = (2, 16)  # nested level inside the single-divergence level
EQUAL, WEAK = 0.003, 0.7  # inner double top/bottom: within 0.3%, DIF at most 70%
NEAR = 0.01  # inner U2 extreme within 1% of the single's U2 extreme
PIVOT = {"BTC": 0.03, "NQ": 0.015}


def label(m):
    if m % 1440 == 0:
        return f"{m // 1440}D"
    if m % 60 == 0:
        return f"{m // 60}h"
    return f"{m}m"


def utc(t):
    return datetime.fromtimestamp(t / 1000, UTC).strftime("%Y-%m-%d %H:%M") if t else ""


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
    m15 = json.load(gzip.open(p)) if p.exists() else []
    since = m15[-1][0] if m15 else int(datetime(2024, 9, 1, tzinfo=UTC).timestamp() * 1000)
    m15 = merge(m15, binance("BTCUSDT", "15m", 15 * MIN, since))
    with gzip.open(p, "wt") as f:
        json.dump(m15, f, separators=(",", ":"))
    return h1, m15


def load_nq():
    with gzip.open(DATA / "nq/NQ_1H.json.gz") as f:
        h1 = json.load(f)
    h1 = merge(h1, yahoo("NQ=F", "1h", "730d"))
    h1 = [r for r in h1 if r[0] % HOUR == 0 and r[0] + HOUR <= NOW]
    d1 = json.load(open(DATA / "nq/NQ_1D.json"))
    fresh = [[r[0] // 86_400_000 * 86_400_000, *r[1:]] for r in yahoo("NQ=F", "1d", "2y")]
    d1 = merge(d1, fresh)
    d1 = [r for r in d1 if r[0] + 22 * HOUR <= NOW]
    return h1, d1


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


def session_bars(rows, minutes):
    n = minutes // 60
    out, cur, key = [], None, None
    for t, o, h, l, c, *_ in rows:
        et = datetime.fromtimestamp(t / 1000, NY)
        day = (et + timedelta(hours=6)).date()
        k = (day, ((et.hour - 18) % 24) // n)
        if cur and k != key:
            out.append(cur)
            cur = None
        if cur is None:
            cur, key = [t, o, h, l, c, t + HOUR], k
        else:
            cur[2], cur[3], cur[4], cur[5] = max(cur[2], h), min(cur[3], l), c, t + HOUR
    return out  # trailing bucket dropped as possibly incomplete


def day_bars(rows, k):
    out = []
    for i in range(0, len(rows) - len(rows) % k if k > 1 else len(rows), k):
        g = rows[i : i + k]
        out.append([g[0][0], g[0][1], max(r[2] for r in g), min(r[3] for r in g), g[-1][4], g[-1][0] + 22 * HOUR])
    return out


def zigzag(rows, th):
    """Swing highs (+1) and lows (-1) that reverse by at least th, plus the open swing."""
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
                piv.append((-1, lo_t))
            elif lo <= hi * (1 - th) and hi_t < lo_t:
                d = -1
                piv.append((1, hi_t))
        elif d == 1:
            if h > hi:
                hi_t, hi = t, h
            elif l <= hi * (1 - th):
                piv.append((1, hi_t))
                d, lo_t, lo = -1, t, l
        else:
            if l < lo:
                lo_t, lo = t, l
            elif h >= lo * (1 + th):
                piv.append((-1, lo_t))
                d, hi_t, hi = 1, t, h
    if d:
        piv.append((1, hi_t) if d > 0 else (-1, lo_t))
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
        self.events, self.zeros = [], []
        fast = slow = dea = tr = None
        prev_c, prev_hist = None, 0.0
        seg, far, armed, returns, origin, zone_prev = 0, False, False, 0, None, False
        first = reset = unit = cur = None
        width = 1 + WIDEN * math.log2(minutes)
        for i, (t, o, h, l, c, tc) in enumerate(bars):
            fast, slow = ema(fast, c, 12), ema(slow, c, 26)
            d = fast - slow
            dea = ema(dea, d, 9)
            hist = d - dea
            delta, prev_hist = hist - prev_hist, hist
            tr = ema(tr, (max(h, prev_c) - min(l, prev_c)) if prev_c else h - l, 26)
            prev_c = c
            b = tr * BAND * width
            self.dif.append(d)
            self.dea.append(dea)
            self.band.append(b)
            if i < 35:
                self.seg.append(0)
                continue
            if seg == 0 or -seg * dea > b:
                seg = 1 if dea > 0 else -1
                far = armed = zone_prev = False
                returns, first, reset, unit, cur = 0, None, None, None, None
            s = seg
            self.seg.append(s)
            if s * dea > self.depart * b:
                if not far or zone_prev:
                    origin = t
                far = armed = True
            zone = far and s * dea <= b
            if zone and armed:
                returns += 1
                armed = False
                self.zeros.append({"seg": s, "t": tc, "i": i, "n": returns, "origin": origin})
            zone_prev = zone
            price, power = (h if s > 0 else l), s * d
            if unit is None and power > OPEN * b:
                unit = {"start": t, "at": t, "price": price, "power": power, "pt": t, "ref": UNIT * b}
            if unit is None:
                continue
            if s * price > s * unit["price"]:
                unit["price"], unit["at"] = price, t
            if power > unit["power"]:
                unit["power"], unit["pt"] = power, t
            if cur and unit["power"] >= first["power"]:
                cur["invalid"] = tc
                cur = None
            if first and cur is None and first["power"] >= first["ref"] and s * unit["price"] > s * first["price"] and unit["power"] < first["power"] and s * delta < 0:
                cur = {"side": -s, "m": minutes, "u1": first, "reset": reset, "u2": unit, "confirm": tc, "invalid": None}
                self.events.append(cur)
            if power <= b:
                first, reset, unit, cur = dict(unit), tc, None, None

    def at(self, t):
        return bisect_right(self.close_t, t) - 1


def ok(e, t):
    return e["invalid"] is None or e["invalid"] > t


def hump(L, s, i):
    lo = hi = i
    while lo > 41 and s * L.dif[lo - 1] > 0:
        lo -= 1
    while hi + 1 < len(L.bars) and s * L.dif[hi + 1] > 0:
        hi += 1
    return lo, hi


def cycle_divs(L, side, a, b, tol=0.0, weak=1.0):
    """Divergences whose U2 extreme falls in [a, b], with cycles split at DIF
    zero crossings. Complements Level.events for weak or lagging U2 waves.
    tol > 0 also accepts a double top or bottom that misses the first extreme
    by at most tol, if its DIF is at most weak times the first cycle's."""
    s = -side
    n = len(L.bars)
    ia, ib = max(L.at(a - 1) + 1, 42), min(L.at(b), n - 2)
    if ia > ib:
        return []
    px = (lambda i: L.bars[i][2]) if s > 0 else (lambda i: L.bars[i][3])
    p = lambda i: s * L.dif[i]
    cands, i = [], ia
    while i > 42 and p(i - 1) > 0:
        i -= 1
    while i <= ib:
        if p(i) <= 0:
            i += 1
            continue
        lo2 = hi2 = i
        while hi2 + 1 < n and p(hi2 + 1) > 0:
            hi2 += 1
        i = hi2 + 1
        idx = range(max(lo2, ia), min(hi2, ib) + 1)
        if len(idx):
            cands.append((lo2, max(idx, key=lambda q: s * px(q))))
    w = max(range(ia, ib + 1), key=lambda q: s * px(q))
    if p(w) <= 0:
        cands.append((w, w))
    out = []
    for lo2, i2 in cands:
        pw2 = max(p(q) for q in range(lo2, i2 + 1))
        j = lo2 - 1
        while j > 42 and p(j) <= L.band[j]:
            j -= 1
        if j <= 42:
            continue
        k = j
        while k > 42 and p(k - 1) > L.band[k - 1]:
            k -= 1
        a1, b1 = hump(L, s, j)
        if i2 - a1 > 400:
            continue
        pw1 = max(p(q) for q in range(a1, b1 + 1))
        i1 = max(range(a1, b1 + 1), key=lambda q: s * px(q))
        p1, p2 = px(i1), px(i2)
        new = s * p2 > s * p1
        if not (pw2 < pw1 and (new or (s * p2 >= s * p1 - tol * p1 and pw2 <= weak * pw1))):
            continue
        c = i2
        while c + 1 < n and p(c + 1) >= p(c):
            c += 1
        c = min(c + 1, n - 1)
        if max(p(q) for q in range(i2, c + 1)) >= pw1:
            continue
        inv, q = None, c
        while q + 1 < n and p(q + 1) > 0:
            q += 1
            if p(q) >= pw1:
                inv = L.bars[q][5]
                break
        out.append({"side": side, "m": L.m, "loose": True, "double": not new, "invalid": inv,
                    "reset": L.bars[j + 1][5], "confirm": L.bars[c][5],
                    "u1": {"start": L.bars[k][0], "price": p1, "power": pw1, "at": L.bars[i1][0],
                           "pt": L.bars[max(range(a1, b1 + 1), key=p)][0]},
                    "u2": {"start": L.bars[lo2][0], "price": p2, "power": pw2, "at": L.bars[i2][0],
                           "pt": L.bars[max(range(lo2, i2 + 1), key=p)][0]}})
    return out


def u2_end(L, ev):
    """Close time at which the single's U2 wave falls back into the band."""
    s, n = -ev["side"], len(L.bars)
    i = min(L.at(ev["u2"]["at"]) + 1, n - 1)
    while i < n - 1 and s * L.dif[i] > L.band[i]:
        i += 1
    return max(L.bars[i][5], ev["confirm"])


class Market:
    def __init__(self, name, base, levels, singles):
        self.name, self.base, self.levels, self.singles = name, base, levels, singles
        self.base_t = [r[0] for r in base]
        self.mains = [m for m in MAINS if m in levels]
        self._idx = {}

    def fill(self, t):
        i = bisect_left(self.base_t, t)
        return (self.base[i][0], self.base[i][1]) if i < len(self.base) else (None, None)

    def events(self, L, side, a, b):
        key = (L.m, side)
        if key not in self._idx:
            lst = sorted((e for e in L.events if e["side"] == side), key=lambda e: e["confirm"])
            self._idx[key] = ([e["confirm"] for e in lst], lst)
        ts, lst = self._idx[key]
        return lst[bisect_left(ts, a) : bisect_right(ts, b)]

    def nested(self, L, ev, side):
        """Largest child of L whose two cycles both sit inside the single's U2:
        its first cycle starts after the single's previous cycle returned to the
        axis, and its U2 extreme is the single's U2 extreme."""
        s, end, ext = -side, u2_end(L, ev), ev["u2"]["price"]
        best = None
        for K in self.levels.values():
            if not NEST[0] <= L.m / K.m <= NEST[1]:
                continue
            cands = self.events(K, side, ev["u2"]["start"], end + L.span)
            cands += cycle_divs(K, side, ev["u2"]["start"], end, EQUAL, WEAK)
            for e in cands:
                p = e["u2"]["price"]
                if not (e["u1"]["start"] >= ev["reset"] and ev["u2"]["start"] <= e["u2"]["at"] <= end
                        and s * ext - NEAR * ext <= s * p <= s * ext + 0.0005 * ext and e["confirm"] <= end + L.span):
                    continue
                sig = max(ev["confirm"], e["confirm"])
                if ok(e, sig) and ok(ev, sig) and (best is None or (-K.m, sig) < best[0]):
                    best = ((-K.m, sig), K, e)
        return best[1:] if best else (None, None)

    def singles_at(self, L, side, pt):
        tol = max(L.span, 2 * HOUR)
        evs = [e for e in self.events(L, side, pt - 60 * L.span, pt + 60 * L.span) if abs(e["u2"]["at"] - pt) <= tol]
        return evs + [e for e in cycle_divs(L, side, pt - L.span, pt + L.span) if abs(e["u2"]["at"] - pt) <= tol]

    def catalog(self):
        """Two-layer structures at every swing high and low, one per single level."""
        found, seen = [], set()
        for typ, pt in zigzag(self.base, PIVOT[self.name]):
            if pt < START - 60 * DAY:
                continue
            for m in self.singles:
                L, best = self.levels[m], None
                for ev in self.singles_at(L, -typ, pt):
                    K, e2 = self.nested(L, ev, -typ)
                    if e2:
                        sig = max(ev["confirm"], e2["confirm"])
                        if best is None or sig < best["sig"]:
                            best = dict(side=-typ, L=L, ev=ev, K=K, e2=e2, sig=sig)
                if best:
                    key = (best["side"], m, best["ev"]["confirm"], best["K"].m, best["e2"]["confirm"])
                    if key not in seen:
                        seen.add(key)
                        found.append(best)
        return sorted(found, key=lambda st: (st["sig"], -st["L"].m))

    def setups(self):
        """Form 1 windows: a main level's first return to the zero band."""
        out = []
        for m in self.mains:
            M = self.levels[m]
            for z in M.zeros:
                if z["n"] != 1 or z["t"] < START - 60 * DAY:
                    continue
                s, i = z["seg"], z["i"]
                a = i
                while a > 0 and M.seg[a - 1] == s and s * M.dea[a - 1] <= APPROACH * M.band[a - 1]:
                    a -= 1
                end = z["t"] + 30 * M.span
                for j in range(i + 1, len(M.bars)):
                    if M.seg[j] != s or s * M.dea[j] > M.depart * M.band[j]:
                        end = min(end, M.close_t[j])
                        break
                out.append(dict(M=M, z=z, side=s, begin=M.close_t[a] - M.span, end=end))
        return out

    def pick(self, structs, su):
        M = su["M"]
        c = [st for st in structs if st["side"] == su["side"] and su["begin"] <= st["sig"] <= su["end"]
             and CHILD[0] <= M.m / st["L"].m <= CHILD[1]]
        return max(c, key=lambda st: (st["L"].m, -st["sig"])) if c else None

    def veto(self, su, t):
        """An opposite single at the main level or longer vetoes the reaction."""
        M = su["M"]
        for L in sorted(self.levels.values(), key=lambda L: L.m):
            if M.m <= L.m <= 4 * M.m:
                for e in self.events(L, -su["side"], su["z"]["origin"] or 0, t):
                    if ok(e, t):
                        return L, e
        return None

    def fresh(self, st, used):
        """Form 2 without a preceding trade: the main level's latest return in
        this segment is its first, and st points back to its zero axis."""
        d, t, best = st["side"], st["sig"], None
        for m in self.mains:
            M = self.levels[m]
            if not CHILD[0] <= m / st["L"].m <= CHILD[1]:
                continue
            i = M.at(t)
            s = M.seg[i]
            if s != -d or abs(M.dea[i]) > APPROACH * M.band[i]:
                continue
            j = i
            while j > 0 and M.seg[j - 1] == s:
                j -= 1
            zs = [z for z in M.zeros if z["seg"] == s and M.close_t[j] <= z["t"] < t]
            if zs and zs[-1]["n"] == 1 and (m, zs[-1]["t"]) not in used:
                best = (M, zs[-1], (m, zs[-1]["t"]))
        return best

    def stop_level(self, st, t):
        rows = self.base[bisect_left(self.base_t, st["ev"]["u2"]["start"]) : bisect_left(self.base_t, t)]
        if not rows:
            return st["ev"]["u2"]["price"]
        return min(r[3] for r in rows) if st["side"] > 0 else max(r[2] for r in rows)

    def stop_time(self, d, level, t0, t1):
        i = bisect_left(self.base_t, t0)
        while i < len(self.base) and (t1 is None or self.base[i][0] + HOUR <= t1):
            if d * (self.base[i][4] - level) < 0:
                return self.base[i][0] + HOUR
            i += 1
        return None

    def chain(self, structs, entries):
        trades, pos, used = [], None, set()

        def close(t, why, st=None):
            nonlocal pos
            tf, px = self.fill(t)
            if tf is None:
                pos.update(exit_t=None, exit=self.base[-1][4], why="持仓中（按最新收盘计）")
            else:
                pos.update(exit_t=tf, exit=px, why=why, exit_st=st)
            trades.append(pos)
            pos = None

        def enter(st, form, M, z=None, fresh=False):
            nonlocal pos
            tf, px = self.fill(st["sig"])
            if tf is not None:
                pos = dict(st=st, form=form, M=M, z=z, fresh=fresh, d=st["side"], signal=st["sig"], entry_t=tf,
                           entry=px, stop=self.stop_level(st, tf))

        def check(t):
            if pos is None:
                return
            out = []
            hit = self.stop_time(pos["d"], pos["stop"], pos["entry_t"], t)
            if hit:
                out.append((hit, "收盘越过进场结构极值"))
            inv = pos["st"]["ev"]["invalid"]
            if inv and inv > pos["signal"] and (t is None or inv <= t):
                out.append((inv, f"{label(pos['st']['L'].m)} 单间失效（U2 的 DIF 超过 U1）"))
            if pos["form"] == 2:
                M = pos["M"]
                j = M.at(pos["entry_t"])
                if M.seg[j] == -pos["d"]:
                    for k in range(j + 1, len(M.bars)):
                        if t is not None and M.close_t[k] > t:
                            break
                        if M.seg[k] == pos["d"]:
                            out.append((M.close_t[k], f"主级别 {label(M.m)} 穿零轴，形态二目标达成"))
                            break
            if out:
                close(*min(out))

        for st in structs:
            check(st["sig"])
            su = entries.get(id(st))
            if pos is None:
                if su:
                    enter(st, 1, su["M"], su["z"])
                else:
                    f = self.fresh(st, used)
                    if f:
                        used.add(f[2])
                        enter(st, 2, f[0], f[1], fresh=True)
                continue
            if st["side"] == pos["d"]:
                if su and su["M"].m > pos["M"].m:
                    pos.update(form=1, M=su["M"], z=su["z"], fresh=False)
                continue
            if su and su["M"].m > pos["M"].m:
                close(st["sig"], f"更大主级别 {label(su['M'].m)} 反向归零轴", st)
                enter(st, 1, su["M"], su["z"])
            elif st["L"].m >= max(pos["st"]["L"].m / 2, pos["M"].m / 12):
                M = pos["M"]
                close(st["sig"], f"反向两层结构 {label(st['L'].m)}–{label(st['K'].m)}", st)
                if su:
                    enter(st, 1, su["M"], su["z"])
                else:
                    enter(st, 2, M)
        check(None)
        if pos:
            close(NOW + HOUR, "")
        for t in trades:
            t["pct"] = (t["exit"] / t["entry"] - 1) * 100 * t["d"]
        return trades

    def run(self, structs):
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
        trades = self.chain([st for st in structs if st["sig"] >= START], entries)
        spans = [(t["entry_t"], t["exit_t"] or NOW) for t in trades]
        keep = []
        for su in sorted(skipped, key=lambda s: -s["M"].m):
            t0 = su["z"]["t"]
            if t0 < START or any(a <= t0 <= b for a, b in spans):
                continue
            if su["why"] == "none" and su["M"].m < 960:
                continue
            if any(k["side"] == su["side"] and abs(k["z"]["t"] - t0) < 10 * DAY for k in keep):
                continue
            keep.append(su)
        return trades, sorted(keep, key=lambda s: s["z"]["t"])


BTC_SINGLES = (5760, 4320, 2880, 1920, 1440, 960, 720, 480, 360, 240, 180, 120, 90, 60)
NQ_SINGLES = (4320, 2880, 1440, 960, 720, 480, 360, 240, 180, 120)


def build_btc():
    h1, m15 = load_btc()
    levels = {}
    for m in (15, 30, 45, 90):
        levels[m] = Level(m, epoch_bars(m15, 15 * MIN, m))
    for m in (60, 120, 180, 240, 360, 480, 720, 960, 1440, 1920, 2880, 4320, 5760, 11520):
        levels[m] = Level(m, epoch_bars(h1, HOUR, m))
    return Market("BTC", h1, levels, BTC_SINGLES)


def build_nq():
    h1, d1 = load_nq()
    levels = {}
    for m in (60, 120, 180, 240, 360, 480, 720, 960):
        levels[m] = Level(m, session_bars(h1, m) if m > 60 else [[r[0], *r[1:5], r[0] + HOUR] for r in h1])
    for k in (1, 2, 3, 4, 8):
        levels[1440 * k] = Level(1440 * k, day_bars(d1, k))
    return Market("NQ", h1, levels, NQ_SINGLES)


# ---------------------------------------------------------------- report

def series(L, lo, hi, kind):
    a = max(0, L.at(lo))
    return [[L.bars[i][5] // MIN, round(L.dea[i] if kind == "DEA" else L.dif[i], 4)] for i in range(a, min(len(L.bars), L.at(hi) + 2))]


def mid_level(mk, hi_m, lo_m):
    cands = [m for m in mk.levels if lo_m < m < hi_m]
    if not cands:
        return None
    target = math.sqrt(hi_m * lo_m)
    return min(cands, key=lambda m: abs(math.log(m / target)))


def unit_marks(ev):
    return [
        {"t": ev["u1"]["pt"] // MIN, "v": ev["u1"]["power"] * -ev["side"], "txt": "U1"},
        {"t": ev["u2"]["pt"] // MIN, "v": ev["u2"]["power"] * -ev["side"], "txt": "U2"},
    ]


def stack(mk, M, st, lo, hi):
    rows = [(M, "DEA", "主级别", [])]
    mid = mid_level(mk, M.m, st["L"].m)
    if mid:
        rows.append((mk.levels[mid], "DEA", "次级", []))
    rows += [(st["L"], "DIF", "单间", unit_marks(st["ev"])), (st["K"], "DIF", "嵌套", unit_marks(st["e2"]))]
    return [
        {"lv": label(L.m), "role": role, "kind": kind, "pts": series(L, lo, hi, kind), "marks": marks,
         "band": round(L.band[max(0, L.at(lo))], 4) if role == "主级别" else 0}
        for L, kind, role, marks in rows
    ]


def price(mk, lo, hi):
    rows = [r for r in mk.base if lo <= r[0] <= hi]
    step = max(1, len(rows) // 700)
    return [[r[0] // MIN, r[4]] for r in rows[::step]]


def describe(ev, L):
    u1, u2 = ev["u1"], ev["u2"]
    kind = "顶背离" if ev["side"] < 0 else "底背离"
    if ev.get("double"):
        kind += f"（{'双顶' if ev['side'] < 0 else '双底'}，价差 {abs(u2['price'] / u1['price'] - 1) * 100:.2f}%）"
    elif ev.get("loose"):
        kind += "（按 DIF 穿零分圈）"
    return (f"{label(L.m)} {kind}：U1 {utc(u1['start'])} 起，{utc(ev['reset'])} 回轴；U2 {utc(u2['start'])} 起。"
            f"价格 {u1['price']:g} → {u2['price']:g}，DIF {u1['power']:.1f} → {u2['power']:.1f}，确认 {utc(ev['confirm'])}。")


def structure_lines(st):
    ev, e2 = st["ev"], st["e2"]
    return [
        "单间 " + describe(ev, st["L"]),
        "嵌套 " + describe(e2, st["K"]) + f" 内层第一圈 {utc(e2['u1']['start'])} 起，晚于单间前一圈回轴 {utc(ev['reset'])}。",
    ]


def path(M, st):
    return f"{label(M.m)} → {label(st['L'].m)} → {label(st['K'].m)}"


def card(mk, t, idx):
    st, M = t["st"], t["M"]
    ev, up = st["ev"], t["d"] > 0
    end = t["exit_t"] or NOW
    lo = min(ev["u1"]["start"], t["z"]["t"]) if t["z"] and t["form"] == 1 else ev["u1"]["start"]
    lo -= int(0.5 * max(t["entry_t"] - lo, M.span))
    hi = min(NOW, end + int(0.35 * max(end - t["entry_t"], M.span)))
    if t["form"] == 1:
        z = t["z"]
        where = "水上归零轴 · 支撑" if up else "水下归零轴 · 压力"
        form = "形态一 · " + ("水上归零轴的反弹" if up else "水下归零轴的反抽")
        head = f"主级别 {label(M.m)} {where}：DEA 于 {utc(z['t'])} 第 {z['n']} 次回到零轴带（离轴始于 {utc(z['origin'])}）。"
    else:
        i = M.at(t["signal"])
        where = "内部背离 · 指向零轴" if t["fresh"] else "反手 · 指向零轴"
        form = "形态二 · " + ("第一次归零后的内部背离" if t["fresh"] else "反手") + "到再次归零 / 穿零"
        if t["fresh"]:
            head = (f"主级别 {label(M.m)} 已于 {utc(t['z']['t'])} 第 {t['z']['n']} 次回到零轴带，内部出现反向两层结构，"
                    f"做到再次归零 / 穿零（进场时 DEA 为零轴带的 {M.dea[i] / M.band[i]:+.1f} 倍）。")
        else:
            head = (f"主级别 {label(M.m)}：上一单的离场结构就是本单的进场结构，方向指向 {label(M.m)} 零轴"
                    f"（进场时 DEA 为零轴带的 {M.dea[i] / M.band[i]:+.1f} 倍）。")
    lines = [head, *structure_lines(st),
             f"进场 {utc(t['entry_t'])} 开盘 {t['entry']:g}，失效价 {t['stop']:g}（1 小时收盘越过即离场）。",
             f"离场 {utc(t['exit_t']) or '—'} · {t['exit']:g} · {t['why']}。"]
    out = {
        "id": idx, "market": mk.name, "kind": t["form"], "side": "多" if up else "空",
        "tag": ("形态一 " + ("反弹" if up else "反抽")) if t["form"] == 1 else ("形态二 " + ("背离" if t["fresh"] else "反手")),
        "path": path(M, st), "main": label(M.m), "form": form, "where": where,
        "entry_t": t["entry_t"] // MIN, "exit_t": (t["exit_t"] or 0) // MIN, "entry": t["entry"], "exit": t["exit"],
        "stop": t["stop"], "pct": round(t["pct"], 2), "reason": t["why"], "open": t["exit_t"] is None,
        "lines": lines, "price": price(mk, lo, hi), "stack": stack(mk, M, st, lo, hi),
    }
    x = t.get("exit_st")
    if x:
        lo2 = x["ev"]["u1"]["start"] - int(0.5 * max(t["exit_t"] - x["ev"]["u1"]["start"], M.span))
        hi2 = min(NOW, t["exit_t"] + int(0.6 * max(t["exit_t"] - lo2, M.span)))
        out["exit_stack"] = stack(mk, M, x, lo2, hi2)
        out["exit_lines"] = structure_lines(x)
        out["exit_path"] = path(M, x)
    return out


def skip_card(mk, su):
    M, s = su["M"], su["side"]
    where = f"{label(M.m)} 第一次{'水上' if s > 0 else '水下'}归零轴（{utc(su['z']['t'])[:10]}）"
    if su["why"] == "veto":
        L, e = su["veto"]
        st = su["st"]
        why = (f"{where}，窗口内有 {label(st['L'].m)}–{label(st['K'].m)} 两层结构，但 {label(L.m)} 已有反向"
               f"{'顶' if e['side'] < 0 else '底'}背离（确认 {utc(e['confirm'])}），长级别否决顺势回轴交易。")
        p = path(M, st)
    else:
        bare = [label(L.m) for L in sorted(mk.levels.values(), key=lambda L: -L.m)
                if CHILD[0] <= M.m / L.m <= CHILD[1]
                and (mk.events(L, s, su["begin"], su["end"]) or cycle_divs(L, s, su["begin"], su["end"]))]
        why = where + "，" + (f"窗口内 {'、'.join(bare)} 有单间，但 U2 内没有嵌套" if bare else "窗口内各子级别都没有单间") + "，不做。"
        p = f"{label(M.m)} → 无两层结构"
    return {"market": mk.name, "side": "多" if s > 0 else "空", "signal": utc(su["z"]["t"])[:10], "path": p, "why": why}


def main():
    cards, blocked = [], []
    for mk in (build_btc(), build_nq()):
        trades, skipped = mk.run(mk.catalog())
        for t in trades:
            cards.append(card(mk, t, len(cards)))
        blocked += [skip_card(mk, su) for su in skipped]
    meta = {"generated": utc(NOW), "start": utc(START)}
    html = TEMPLATE.replace("__DATA__", json.dumps({"cards": cards, "blocked": blocked, "meta": meta}, ensure_ascii=False, separators=(",", ":")))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    for c in cards:
        print(f"{c['market']:3} {c['form'][:3]} {c['side']} {c['path']:<16} {utc(c['entry_t'] * MIN)} {c['entry']:>9.0f} → "
              f"{utc(c['exit_t'] * MIN) or 'open':<16} {c['exit']:>9.0f} {c['pct']:+7.2f}%  {c['reason']}")
    for mkt in ("BTC", "NQ"):
        cs = [c for c in cards if c["market"] == mkt]
        done = [c for c in cs if not c["open"]]
        print(f"{mkt}: {len(cs)} 单，平仓 {len(done)}，胜 {sum(c['pct'] > 0 for c in done)}，合计 {sum(c['pct'] for c in cs):+.1f}%")
    for b in blocked:
        print("未进场", b["market"], b["side"], b["path"], b["signal"], b["why"])


TEMPLATE = (Path(__file__).resolve().parent / "dynamic_review_template.html").read_text(encoding="utf-8")

if __name__ == "__main__":
    main()
