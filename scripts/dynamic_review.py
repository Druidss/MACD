"""Dynamic main-level review for BTC and NQ.

Renders the judged trade list (REVIEW) for the framework in
docs/momentum/README.md into output/momentum/review.html. The windows are a
reviewer's reading; inside each window the MACD units, single-interval
divergences and nested children are located from data.
All times are UTC milliseconds.
"""

import gzip
import json
import math
import time
import urllib.parse
import urllib.request
from bisect import bisect_right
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
NY = ZoneInfo("America/New_York")
START = int(datetime(2025, 1, 1, tzinfo=UTC).timestamp() * 1000)
NOW = int(time.time() * 1000)

BAND, WIDEN, DEPART = 0.25, 0.12, 1.6
UNIT = 1.6  # a reference unit (U1) must leave the band by this multiple
OPEN = 1.25  # any unit, including a weak U2, opens once DIF leaves this multiple
CHILD = (1.5, 12)  # first-generation child ratio range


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


# ------------------------------------------------------------ structure

def ema(last, x, n):
    return x if last is None else last + 2 / (n + 1) * (x - last)


class Level:
    def __init__(self, minutes, bars):
        self.m, self.span, self.bars = minutes, minutes * MIN, bars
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
            if s * dea > DEPART * b:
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


def live(ev, t):
    return ev["invalid"] is None or ev["invalid"] > t


def ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC).timestamp() * 1000)


# ------------------------------------------------------------- judged list
# The windows below are a reviewer's reading of the charts, not rules.
# For each window the script finds the largest first-generation child that
# shows a single-interval divergence, then the largest nested child inside
# its U2. kind 1 = reaction off the main level's first zero-axis return,
# kind 2 = internal opposite divergence running to the re-return / cross,
# kind 0 = vetoed by a longer level's opposite single, kind -1 = no single.

REVIEW = [
    dict(market="BTC", kind=1, main=720, side=-1, entry=("2025-03-20", "2025-03-27"), exit=("2025-04-05", "2025-04-10"),
         note="12h 自 2 月下杀后第一次水下回轴；反抽的单间在 1h（12h 的次三），嵌套 30m。"),
    dict(market="BTC", kind=2, main=720, side=1, entry=("2025-04-05", "2025-04-10"), exit="zero",
         note="反抽空的离场点同时是 12h 内部的底背离，按形态二做到 12h 再次回轴 / 穿零轴。"),
    dict(market="BTC", kind=-1, main=1920, side=1, entry=("2025-06-19", "2025-06-24"),
         note="32h 与 1D 第一次水上回轴，但 98.2k 回踩在 90m–16h 各级 DIF 都强于前一圈，没有单间，框架不做；随后涨到 123k，属于漏掉的 V 型。"),
    dict(market="BTC", kind=0, main=960, side=1, entry=("2025-10-10", "2025-10-18"), veto=([1440, 2880], "2025-09-25", "2025-10-12"),
         note="16h 第一次水上回轴，但 1D / 2D 在 126k 已出顶背离，长级别反向单间否定顺势回轴的多单。随后 BTC 跌到 80.6k。"),
    dict(market="BTC", kind=1, main=1440, side=-1, entry=("2025-12-05", "2025-12-11"), exit=("2025-12-15", "2025-12-20"),
         note="1D 第一次水下回轴，94.6k 反抽见单间；只做到 1D 内部第一个反向嵌套。"),
    dict(market="BTC", kind=1, main=2880, side=-1, entry=("2026-01-12", "2026-01-17"), exit=("2026-02-03", "2026-02-09"),
         note="口述例一：2D 水下第一次归零轴，做反抽空。口述为 12h 单间、12h–90m 嵌套；按 12/26/9 计算，12h 的 U2 DIF 峰值略高于 U1，严格比较下最大的合格单间是 6h，嵌套 30m。"),
    dict(market="BTC", kind=2, main=2880, side=1, entry=("2026-02-04", "2026-02-09"), exit="zero",
         note="60k 的底背离是 2D 第一次回轴后的内部背离，做到 2D 再次回轴。"),
    dict(market="BTC", kind=1, main=5760, side=-1, entry=("2026-05-04", "2026-05-09"), exit=("2026-06-24", "2026-07-05"),
         note="口述例二：4D 水下第一次回轴，2D 无单间，16h 出单间（次二），内部嵌套一级后做空。口述嵌套为 4h，数据中最大的合格嵌套是 8h。离场：口述为 8 月 32h 单间 + 32h–4h 嵌套；数据里 57.8k 的底背离在 6 月底–7 月初完成（2D 单间 + 嵌套），8 月 62.3k 只是更高的低点。"),
    dict(market="BTC", kind=2, main=5760, side=1, entry=("2026-06-24", "2026-07-05"), exit=("2026-09-18", "2026-10-04"),
         note="32h 单间 + 嵌套推动 32h 归零轴并穿零，价格传递到 4D / 8D；做到 8D 的反抽位置。"),
    dict(market="BTC", kind=1, main=11520, side=-1, entry=("2026-09-18", "2026-10-04"), exit=("2026-12-02", "2026-12-08"),
         note="口述例三：8D 水下反抽；8D 的 DEA 未进入零轴带，按人工判读视作第一次回轴。内部由 16h 背离推动，次四 V 反当作 32h 使用。"),
    dict(market="NQ", kind=-1, main=960, side=-1, entry=("2025-03-24", "2025-03-28"),
         note="16h 第一次水下回轴，20.5k 反抽的 DIF 强于前一圈，没有单间，框架不做；随后关税暴跌到 16.5k。"),
    dict(market="NQ", kind=-1, main=1440, side=1, entry=("2025-04-04", "2025-04-10"),
         note="16.5k 是 V 型底，2h–16h 的 U2 都强于 U1，没有底背离，形态二不成立。"),
    dict(market="NQ", kind=-1, main=960, side=1, entry=("2025-06-17", "2025-06-24"),
         note="16h 第一次水上回轴，21.4k 回踩的 DIF 强于前一圈，没有单间。"),
    dict(market="NQ", kind=-1, main=2880, side=1, entry=("2025-11-17", "2025-11-25"),
         note="2D 第一次水上回轴，23.9k 回踩在 3h–16h 都是 U2 更强，没有单间。"),
    dict(market="NQ", kind=1, main=1440, side=1, entry=("2025-08-18", "2025-09-04"), exit=("2025-10-06", "2025-10-31"),
         note="1D 第一次水上回轴。"),
    dict(market="NQ", kind=1, main=720, side=1, entry=("2026-06-05", "2026-06-12"), exit=("2026-06-13", "2026-06-25"),
         note="12h 第一次水上回轴；更大的 1D、2D 此时为再次回轴，只给背景。"),
    dict(market="NQ", kind=1, main=720, side=1, entry=("2026-08-19", "2026-08-27"), exit=("2026-09-20", "2026-10-08"),
         note="12h 第一次水上回轴。"),
    dict(market="NQ", kind=1, main=720, side=-1, entry=("2026-12-01", "2026-12-05"), exit=("2026-12-09", "2026-12-14"),
         note="12h 第一次水下回轴，反抽 27.8k 见单间。"),
]


def loose_event(L, side, a, b):
    """Plain two-unit divergence around the price extreme of [a, b].

    Fallback for weak or lagging U2s the strict scanner rejects: units are DIF
    humps beyond the band, U1 is the previous hump, and U2 is read as the DIF
    at the price extreme itself.
    """
    s = -side
    idx = [i for i in range(len(L.bars)) if a <= L.bars[i][5] <= b and i > 35]
    if not idx:
        return None
    px = lambda i: L.bars[i][2] if s > 0 else L.bars[i][3]
    i2 = max(idx, key=lambda i: s * px(i))
    p = lambda i: s * L.dif[i]
    lo2 = hi2 = i2
    while lo2 > 0 and p(lo2 - 1) > 0:
        lo2 -= 1
    while hi2 + 1 < len(L.bars) and p(hi2 + 1) > 0:
        hi2 += 1
    if p(i2) <= 0 and lo2 == hi2:
        return None
    u2 = range(lo2, hi2 + 1)
    j = lo2 - 1
    while j > 0 and p(j) <= L.band[j]:
        j -= 1
    reset = L.bars[j + 1][5]
    k = j
    while k > 0 and p(k - 1) > L.band[k - 1]:
        k -= 1
    if j <= 0 or i2 - k > 400:
        return None
    u1 = range(k, j + 1)
    pw1, pw2 = max(p(i) for i in u1), p(i2)
    pr1 = max(u1, key=lambda i: s * px(i))
    if s * px(i2) < s * px(pr1) * (1 - 0.002 * s) or pw2 >= pw1:
        return None
    c = i2
    while c + 1 < len(L.bars) and (p(c + 1) >= p(c) or c < i2):
        c += 1
    c = min(c + 1, len(L.bars) - 1)
    pt = lambda r: max(r, key=p)
    return {
        "side": side, "m": L.m, "loose": True, "invalid": None, "reset": reset, "confirm": L.bars[c][5],
        "u1": {"start": L.bars[k][0], "price": px(pr1), "power": pw1, "pt": L.bars[pt(u1)][0], "at": L.bars[pr1][0]},
        "u2": {"start": L.bars[lo2][0], "price": px(i2), "power": pw2, "pt": L.bars[i2][0], "at": L.bars[i2][0]},
    }


class Market:
    def __init__(self, name, base, levels):
        self.name, self.base, self.levels = name, base, levels
        self.base_t = [r[0] for r in base]

    def fill(self, t):
        i = bisect_right(self.base_t, t - 1)
        return (self.base[i][0], self.base[i][1]) if i < len(self.base) else (None, None)

    def nested(self, L, ev, side):
        best = None
        a, b = max(ev["u2"]["start"], ev["u2"]["at"] - L.span), ev["confirm"] + 2 * L.span
        for K in self.levels.values():
            if not CHILD[0] <= L.m / K.m <= CHILD[1]:
                continue
            evs = [e for e in K.events if e["side"] == side and a <= e["confirm"] <= b and e["invalid"] is None]
            if not evs:
                lo = loose_event(K, side, ev["u2"]["start"], ev["confirm"] + L.span)
                evs = [lo] if lo and lo["confirm"] <= b else []
            for e2 in evs:
                t = max(ev["confirm"], e2["confirm"])
                key = (e2["u1"]["start"] < ev["reset"], not live(e2, t), -K.m, abs(e2["confirm"] - ev["confirm"]))
                if best is None or key < best[0]:
                    best = (key, K, e2)
        return (None, None) if best is None else best[1:]

    def find(self, M, side, a, b, ratio=CHILD):
        """Largest child of M with a single in [a, b]; prefer ones that are nested."""
        found = []
        for L in self.levels.values():
            if not ratio[0] <= M.m / L.m <= ratio[1]:
                continue
            evs = [e for e in L.events if e["side"] == side and a <= e["confirm"] <= b and e["invalid"] is None]
            if not evs:
                lo = loose_event(L, side, a, b)
                evs = [lo] if lo else []
            if not evs:
                continue
            ev = min(evs, key=lambda e: (not live(e, e["confirm"] + 2 * L.span), side * e["u2"]["price"]))
            K, e2 = self.nested(L, ev, side)
            found.append(((e2 is None, -L.m), L, ev, K, e2))
        return min(found, key=lambda f: f[0])[1:] if found else None

    def zero_near(self, M, seg, t):
        zs = [z for z in M.zeros if z["seg"] == seg and z["t"] <= t + 3 * M.span]
        return zs[-1] if zs and t - zs[-1]["t"] < 60 * M.span else None

    def judge(self, spec):
        M, side = self.levels[spec["main"]], spec["side"]
        a, b = ms(spec["entry"][0]), ms(spec["entry"][1]) + 86_400_000
        hit = None if spec["kind"] == -1 else self.find(M, side, a, b)
        if hit is None:
            if spec["kind"] != -1:
                print("未找到结构", self.name, spec["entry"])
            return dict(spec, M=M, d=side, signal=a, L1=None, L2=None, veto=None)
        L1, ev, L2, e2 = hit
        sig = max(ev["confirm"], e2["confirm"] if e2 else 0)
        t = dict(spec, M=M, L1=L1, ev=ev, L2=L2, e2=e2, signal=sig, d=side)
        t["zero"] = self.zero_near(M, side if spec["kind"] == 1 else -side, sig)
        if spec["kind"] == 0:
            levels, va, vb = spec["veto"]
            vs = [(self.levels[m], e) for m in levels for e in self.levels[m].events if e["side"] == -side and ms(va) <= e["confirm"] <= ms(vb) + 86_400_000]
            t["veto"] = max(vs, key=lambda x: (x[0].m, x[1]["confirm"])) if vs else None
            return t
        t["entry_t"], t["entry"] = self.fill(sig)
        if spec["exit"] == "zero":
            zs = [z["t"] for z in M.zeros if z["t"] > t["entry_t"]]
            flips = [M.close_t[j] for j in range(M.at(t["entry_t"]) + 1, len(M.bars)) if M.seg[j] and M.seg[j] != M.seg[M.at(t["entry_t"])]]
            te = min(zs[:1] + flips[:1]) if zs or flips else None
            t["reason"] = f"主级别 {label(M.m)} 再次回轴 / 穿零轴"
        else:
            x = self.find(M, -side, ms(spec["exit"][0]), ms(spec["exit"][1]) + 86_400_000, (1.5, 16))
            te = None
            if x:
                X, ex, Y, ey = x
                te = max(ex["confirm"], ey["confirm"] if ey else 0)
                t["exit_struct"] = x
                t["reason"] = f"反向单间 {label(X.m)}" + (f" + 嵌套 {label(Y.m)}" if Y else "（无嵌套，按单间离场）")
        j = M.at(t["entry_t"])
        flip = next((M.close_t[k] for k in range(j + 1, len(M.bars)) if M.seg[k] and M.seg[k] != M.seg[j]), None)
        if flip and (te is None or flip < te):
            te, t["reason"] = flip, f"主级别 {label(M.m)} 穿零轴（未见反向结构）"
            t.pop("exit_struct", None)
        if te is None or self.fill(te)[0] is None:
            t["exit_t"], t["exit"], t["reason"] = None, self.base[-1][4], "持仓中（按最新收盘计）"
        else:
            t["exit_t"], t["exit"] = self.fill(te)
        t["pct"] = (t["exit"] / t["entry"] - 1) * 100 * side
        return t


def build_btc():
    h1, m15 = load_btc()
    levels = {}
    for m in (30, 45, 90):
        levels[m] = Level(m, epoch_bars(m15, 15 * MIN, m))
    for m in (60, 120, 180, 240, 360, 480, 720, 960, 1440, 1920, 2880, 4320, 5760, 11520):
        levels[m] = Level(m, epoch_bars(h1, HOUR, m))
    return Market("BTC", h1, levels)


def build_nq():
    h1, d1 = load_nq()
    levels = {}
    for m in (60, 120, 180, 240, 360, 480, 720, 960):
        levels[m] = Level(m, session_bars(h1, m) if m > 60 else [[r[0], *r[1:5], r[0] + HOUR] for r in h1])
    for k in (1, 2, 3, 4, 8):
        levels[1440 * k] = Level(1440 * k, day_bars(d1, k))
    return Market("NQ", h1, levels)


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
    if not ev:
        return []
    return [
        {"t": ev["u1"]["pt"] // MIN, "v": ev["u1"]["power"] * -ev["side"], "txt": "U1"},
        {"t": ev["u2"]["pt"] // MIN, "v": ev["u2"]["power"] * -ev["side"], "txt": "U2"},
    ]


def stack(mk, M, L1, ev, L2, e2, lo, hi):
    if L2 is None:
        small = [m for m in mk.levels if m < L1.m]
        L2 = mk.levels[min(small, key=lambda m: abs(math.log(L1.m / m / 4)))] if small else None
    mid = mid_level(mk, M.m, L1.m)
    rows = [(M, "DEA", "主级别", [])]
    if mid:
        rows.append((mk.levels[mid], "DEA", "次级", []))
    rows.append((L1, "DIF", "单间", unit_marks(ev)))
    if L2:
        rows.append((L2, "DIF", "嵌套" if e2 else "次级（无嵌套）", unit_marks(e2)))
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
    if ev.get("loose"):
        kind += "（宽松识别：U2 取价格极值处 DIF）"
    return (f"{label(L.m)} {kind}：U1 {utc(u1['start'])} 起，{utc(ev['reset'])} 回轴；U2 {utc(u2['start'])} 起。"
            f"价格 {u1['price']:g} → {u2['price']:g}，DIF {u1['power']:.1f} → {u2['power']:.1f}，确认 {utc(ev['confirm'])}。")


FORMS = {1: "形态一 · 第一次归零轴的反抽", 2: "形态二 · 内部背离到再次归零 / 穿零", 0: "拦截 · 长级别反向单间"}


def card(mk, t, idx):
    M, z, L1, ev, L2, e2 = t["M"], t["zero"], t["L1"], t["ev"], t["L2"], t["e2"]
    end = t["exit_t"] or NOW
    lo = min(ev["u1"]["start"], z["t"] if z else ev["u1"]["start"])
    lo -= int(0.5 * max(t["entry_t"] - lo, M.span))
    hi = min(NOW, end + int(0.35 * max(end - t["entry_t"], M.span)))
    under = (t["side"] if t["kind"] == 1 else -t["side"]) < 0
    where = "水下归零轴 · 压力" if under else "水上归零轴 · 支撑"
    zline = (f"DEA 于 {utc(z['t'])} 第 {z['n']} 次回到零轴带（离轴始于 {utc(z['origin'])}）。" if z
             else "DEA 接近零轴但未进入零轴带，按人工判读处理。")
    nest = ("嵌套 " + describe(e2, L2)) if e2 else f"嵌套：{label(L1.m)} 的子级别未找到合格嵌套，按单间处理（降级）。"
    lines = [
        f"主级别 {label(M.m)} {where}：{zline}",
        "单间 " + describe(ev, L1),
        nest,
        f"进场 {utc(t['entry_t'])} 开盘 {t['entry']:g}。",
        f"离场 {utc(t['exit_t']) or '—'} · {t['exit']:g} · {t['reason']}。",
        "判读：" + t["note"],
    ]
    out = {
        "id": idx, "market": mk.name, "kind": t["kind"], "side": "多" if t["d"] > 0 else "空",
        "path": f"{label(M.m)} → {label(L1.m)} → {label(L2.m) if L2 else '—'}", "main": label(M.m),
        "form": FORMS[t["kind"]], "where": where,
        "entry_t": t["entry_t"] // MIN, "exit_t": (t["exit_t"] or 0) // MIN, "entry": t["entry"], "exit": t["exit"],
        "pct": round(t["pct"], 2), "reason": t["reason"], "open": t["exit_t"] is None,
        "lines": lines, "price": price(mk, lo, hi), "stack": stack(mk, M, L1, ev, L2, e2, lo, hi),
    }
    if "exit_struct" in t:
        X, ex, Y, ey = t["exit_struct"]
        lo2 = ex["u1"]["start"] - int(0.5 * max(t["exit_t"] - ex["u1"]["start"], M.span))
        hi2 = min(NOW, t["exit_t"] + int(0.6 * max(t["exit_t"] - lo2, M.span)))
        out["exit_stack"] = stack(mk, M, X, ex, Y, ey, lo2, hi2)
        out["exit_lines"] = ["离场 " + describe(ex, X), ("嵌套 " + describe(ey, Y)) if ey else "嵌套：未找到，按单间离场。"]
        out["exit_path"] = f"{label(M.m)} → {label(X.m)} → {label(Y.m) if Y else '—'}"
    return out


def blocked_card(mk, b):
    M, L1, v = b["M"], b["L1"], b["veto"]
    why = (f"{label(v[0].m)} 已有反向{'底' if v[1]['side'] > 0 else '顶'}背离（确认 {utc(v[1]['confirm'])}），否定 {label(M.m)} 顺势回轴交易。 " if v else "")
    path = label(M.m) + (f" → {label(L1.m)} → {label(b['L2'].m) if b['L2'] else '—'}" if L1 else " → 无单间")
    return {"market": mk.name, "side": "多" if b["d"] > 0 else "空", "signal": utc(b["signal"])[:10],
            "path": path, "why": why + b["note"]}


def main():
    cards, blocked = [], []
    for mk in (build_btc(), build_nq()):
        for spec in (s for s in REVIEW if s["market"] == mk.name):
            t = mk.judge(spec)
            if t["kind"] <= 0 or t["L1"] is None:
                blocked.append(blocked_card(mk, t))
            else:
                cards.append(card(mk, t, len(cards)))
    cards.sort(key=lambda c: (c["market"], c["entry_t"]))
    meta = {"generated": utc(NOW), "start": utc(START)}
    html = TEMPLATE.replace("__DATA__", json.dumps({"cards": cards, "blocked": blocked, "meta": meta}, ensure_ascii=False, separators=(",", ":")))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    for c in cards:
        print(f"{c['market']} {c['form'][:3]} {c['side']} {c['path']:<16} {utc(c['entry_t'] * MIN)} {c['entry']:>9.0f} → {utc(c['exit_t'] * MIN) or 'open':<16} {c['exit']:>9.0f} {c['pct']:+7.2f}%  {c['reason']}")
    for b in blocked:
        print("拦截", b["market"], b["side"], b["path"], b["signal"], b["why"])


TEMPLATE = (Path(__file__).resolve().parent / "dynamic_review_template.html").read_text(encoding="utf-8")

if __name__ == "__main__":
    main()
