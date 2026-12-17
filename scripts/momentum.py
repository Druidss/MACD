"""Streaming counterpart to Momentum.pine. All times are UTC milliseconds."""

from dataclasses import dataclass
from math import log2

MIN = 60000


@dataclass(frozen=True)
class Config:
    middle: int = 8  # chart bars
    ratio: int = 8  # long / middle
    inner1: int = 1
    inner2: int = 2
    upgrade: bool = True
    returns: int = 2
    gaps: int = 2
    environment: int = 6
    use_v: bool = True
    fast: int = 12
    slow: int = 26
    signal: int = 9
    ema: int = 21
    reference: int = 52
    band: float = 0.25
    widening: float = 0.12
    depart: float = 1.6
    weak: float = 2.5
    volume: float = 1.0
    lifetime: float = 1.0  # in long bars
    require_ema: bool = False

    def __post_init__(self):
        if not (
            1 <= self.inner1 < self.inner2 < self.middle
            and self.ratio > 1
            and self.returns >= 2
            and self.gaps >= 2
            and self.environment >= 2
            and self.fast < self.slow
            and self.depart > 1
            and self.band > 0
            and self.weak >= 1
            and self.lifetime > 0
        ):
            raise ValueError("Invalid hierarchy or momentum parameters")


@dataclass(frozen=True)
class Unit:
    start: int
    at: int
    price: float
    power: float


@dataclass(frozen=True)
class Divergence:
    side: int  # +1 bottom, -1 top
    first: Unit
    reset: int
    second: Unit
    confirmed: int


def ema(last, sample, period):
    return sample if last is None else last + 2.0 / (period + 1) * (sample - last)


class Level:
    def __init__(self, cfg, n, step):
        self.cfg, self.n, self.span = cfg, n, n * step
        self.bucket = None
        self.bars = []
        self.fast = self.slow = self.avg = self.ref = self.tr = self.amplitude = None
        self.dif = self.dea = self.hist = self.delta = 0.0
        self.zone = self.seg = 0
        self.far = False
        self.armed = False
        self.push = False
        self.returns = self.gaps = self.heap = 0
        self.origin = self.reset = 0
        self.first = self.unit = self.event = None
        self.bias = None
        self.v_side = self.v_time = self.completed = 0
        self.possible = self.possible_at = 0

    def feed(self, row, step):
        t, o, h, l, c = row[:5]
        start = t if self.n == 1 else t // self.span * self.span
        if self.bucket and self.bucket[0] != start:
            # First actual bar after a gap confirms the prior partial bucket.
            self.finish(*self.bucket, t + step)
            self.bucket = None
        if self.bucket is None:
            self.bucket = [start, o, h, l, c]
        else:
            b = self.bucket
            b[2], b[3], b[4] = max(b[2], h), min(b[3], l), c
        if self.n == 1 or t + step >= start + self.span:
            self.finish(*self.bucket, t + step)
            self.bucket = None
        if (
            self.event
            and (l if self.event.side > 0 else h) * self.event.side
            < self.event.second.price * self.event.side
        ):
            self.event = None

    def finish(self, t, o, h, l, c, now):
        p = self.cfg
        prev = self.bars[-1][4] if self.bars else c
        self.fast = ema(self.fast, c, p.fast)
        self.slow = ema(self.slow, c, p.slow)
        old_avg = self.avg
        self.avg = ema(self.avg, c, p.ema)
        self.ref = ema(self.ref, c, p.reference)
        self.tr = ema(self.tr, max(h, prev) - min(l, prev), p.slow)
        self.dif = self.fast - self.slow
        self.dea = ema(self.dea, self.dif, p.signal)
        old = self.hist
        self.hist = self.dif - self.dea
        self.delta = self.hist - old
        self.amplitude = ema(self.amplitude, abs(self.hist), p.slow)
        if old_avg is not None:
            self.turn(prev - old_avg, c - self.avg, now)
        self.bars.append((t, o, h, l, c, self.avg, self.ref, self.dif, self.dea))
        self.observe(t, h, l, now)
        self.update_candidate(now)

    def update_candidate(self, now):
        condition = (
            -self.seg
            if self.gaps >= self.cfg.gaps and self.seg * self.dea <= self.width
            else 0
        )
        if condition and condition != self.possible:
            self.possible_at = now
        self.possible = condition

    def turn(self, before, after, now):
        if self.v_side * after < 0:
            self.v_side = 0
        s = self.seg
        if (
            self.returns >= 2
            and s * before >= 0 > s * after
            and -s * self.hist > self.amplitude * self.cfg.volume
            and s * self.delta < 0
        ):
            self.v_side, self.v_time = -s, now

    def observe(self, t, h, l, now):
        p = self.cfg
        band = self.tr * p.band * (1 + p.widening * log2(self.span / MIN))
        self.width = band
        opposite = -self.seg * self.dea
        # Remember a strong opposite histogram throughout this crossing, even if
        # the column has contracted by the time the slow line leaves the band.
        self.push = opposite > 0 and (
            self.push or -self.seg * self.hist > self.amplitude * p.volume
        )
        changed = (not self.seg and self.dea != 0) or (
            opposite > band and (self.push or opposite > band * p.weak)
        )
        if changed:
            self.seg = 1 if self.dea > 0 else -1
            self.first = self.unit = None
            self.bias = None
            self.completed = 0
            self.far = False
            self.armed = False
            self.push = False
            self.returns = self.gaps = self.heap = 0
        s = self.seg
        if s * self.dea > band * p.depart:
            if not self.far or self.zone:
                self.origin = t
            self.far = True
            self.armed = True
        self.zone = s if self.far and s * self.dea <= band else 0
        if self.armed and self.zone:
            self.returns += 1
            self.armed = False
        if not s:
            return

        price = h if s > 0 else l
        strength = s * self.dif
        if self.bias and strength >= self.bias.first.power:
            self.bias = None
        if self.unit is None and (
            strength > band * p.depart or (changed and strength > band)
        ):
            self.unit = Unit(t, t, price, strength)
            self.heap = 0
            if self.event and self.event.side == -s:
                self.event = None
        if self.unit is None:
            return
        # A separated resumption must be inside one unit, before either line returns.
        if self.zone or s * self.dif <= band:
            self.heap = 0
        elif s * self.hist > 0:
            if self.heap == -1:
                self.gaps += 1
            self.heap = 1
        elif s * self.hist < 0 and self.heap == 1:
            self.heap = -1
        u = self.unit
        better = s * price > s * u.price
        u = self.unit = Unit(
            u.start,
            t if better else u.at,
            price if better else u.price,
            max(u.power, strength),
        )
        if self.first:
            if u.power >= self.first.power and self.event and self.event.side == -s:
                self.event = None
            if (
                s * u.price > s * self.first.price
                and 0 < u.power < self.first.power
                and s * self.delta < 0
                and (not self.event or self.event.second != u)
            ):
                self.event = Divergence(-s, self.first, self.reset, u, now)
                self.bias = self.event
        if s * self.dif <= band:
            self.completed += 1
            self.first, self.reset, self.unit = u, now, None


def nested(mid, inner, now, lifetime):
    return (
        mid is not None
        and inner is not None
        and mid.side == inner.side
        and mid.reset <= inner.first.start
        and now - min(mid.confirmed, inner.confirmed) <= lifetime
    )


class Engine:
    def __init__(self, cfg, step):
        self.cfg, self.step = cfg, step

        def half(n):
            return max(1, (n + 1) // 2)

        macro = cfg.middle * cfg.ratio * cfg.environment
        context = [max(1, (macro + d // 2) // d) for d in (1, 2, 4, 8, 16)]
        self.by_n = {
            n: Level(cfg, n, step)
            for n in sorted(
                {
                    1,
                    cfg.inner1,
                    cfg.inner2,
                    cfg.middle,
                    cfg.middle * cfg.ratio,
                    half(cfg.middle),
                    half(cfg.inner1),
                    half(cfg.inner2),
                    *context,
                }
            )
        }
        self.context = [self.by_n[n] for n in context]
        self.levels = self.by_n.values()
        self.base = self.by_n[1]
        self.long = self.by_n[cfg.middle * cfg.ratio]
        self.mid = self.by_n[cfg.middle]
        self.fourth = self.by_n[half(cfg.middle)]
        self.routes = [(self.mid, (cfg.inner1, cfg.inner2))]
        if cfg.upgrade:
            self.routes.append(
                (
                    self.fourth,
                    sorted(
                        {
                            half(n)
                            for n in (cfg.inner1, cfg.inner2)
                            if n >= 2 and half(n) < self.fourth.n
                        }
                    ),
                )
            )
        self.used = {}
        self.position = self.pending = None
        self.trades = []
        self.counts = [0] * 4
        self.stage = self.promotions = 0
        self.promoted = False
        self.rejected = {}

    def veto(self, side):
        # A long-frame divergence survives the short-lived execution pulse.
        reasons = []
        if self.long.bias and self.long.bias.side == -side:
            reasons.append(("长级别单间", self.long))
        env, second, third, driver, small = self.context
        if len(env.bars) >= self.cfg.slow and env.zone == -side:
            for x in (second, third, driver):
                if x.bias and x.bias.side == -side and x.bias.confirmed >= env.origin:
                    reasons.append(("上级内部单间", x))
            if self.cfg.use_v and small.v_side == -side and small.v_time >= env.origin:
                reasons.append(("上级内部V反", small))
            elif (
                self.cfg.use_v
                and small.possible == -side
                and small.possible_at >= env.origin
            ):
                reasons.append(("上级内部V反候选", small))
        return reasons

    def qualified(self):
        x = self.fourth
        return (
            self.cfg.upgrade
            and x.returns >= self.cfg.returns
            and x.gaps >= self.cfg.gaps
        )

    def update(self, row, duration=None):
        t, o, _h, _l, c = row[:5]
        duration = self.step if duration is None else duration
        now = t + duration
        if self.pending:
            if self.position:
                self.position.update(exit=t, sell=o, reason=self.pending)
                self.position = None
            else:
                self.position = self.pending
                self.position.update(entry=t, buy=o)
                self.trades.append(self.position)
            self.pending = None

        for level in self.levels:
            level.feed(row, duration)
        b, z = self.base, self.long
        if len(z.bars) < self.cfg.slow:
            return
        qualified = self.qualified()
        if qualified and not self.promoted:
            self.promotions += 1
        self.promoted = qualified
        age = self.cfg.lifetime * z.span
        self.stage = int(bool(z.zone))
        pick = None
        reverse = False
        for m, children in self.routes:
            mid = m.event
            if not mid or now - mid.confirmed > age:
                continue
            if m is self.fourth and (not qualified or m.seg != -mid.side):
                continue
            best = None
            for n in children:
                level = self.by_n[n]
                if nested(mid, level.event, now, age) and (
                    not best or level.event.confirmed >= best.event.confirmed
                ):
                    best = level
            if (
                self.position
                and best
                and mid.side == -self.position["side"]
                and mid.confirmed > self.position["entry"]
            ):
                reverse = True
            if z.zone == mid.side and z.origin <= mid.reset:
                self.stage = max(self.stage, 3 if best else 2)
                if best and pick is None and self.used.get(m.n) != mid.reset:
                    pick = m, best
        for i in range(self.stage):
            self.counts[i] += 1
        if self.position:
            q = self.position
            s = q["side"]
            m = self.by_n[q["middle"]]
            if s * c < s * q["stop"]:
                self.pending = "中层极值失守"
            elif z.seg != s:
                self.pending = "长级别有效破轴"
            elif self.veto(s):
                self.pending = "反向结构确认"
            elif reverse:
                self.pending = "反向嵌套"
            elif s * m.dea > 0 and s * (c - m.avg) < 0:
                self.pending = "中层过轴后失守均线"
        elif pick:
            m, best = pick
            mid = m.event
            s = mid.side
            if s * b.delta > 0 and (not self.cfg.require_ema or s * (c - b.avg) > 0):
                reasons = self.veto(s)
                if reasons:
                    key = (m.n, mid.reset)
                    if key not in self.rejected:
                        self.rejected[key] = {
                            "signal": now,
                            "side": s,
                            "middle": m.n,
                            "n": best.n,
                            "mid": mid,
                            "inner": best.event,
                            "price": c,
                            "stamp": t,
                            "zone": self.context[0].zone,
                            "reasons": [
                                (
                                    kind,
                                    x.n,
                                    x.bias,
                                    x.possible_at
                                    if kind.endswith("候选")
                                    else x.v_time,
                                )
                                for kind, x in reasons
                            ],
                            "states": [
                                (
                                    x.n,
                                    x.seg,
                                    x.completed,
                                    x.unit is not None,
                                    x.bias,
                                    x.v_side,
                                    x.dea,
                                    x.width,
                                )
                                for x in self.context
                            ],
                        }
                    return
                self.counts[3] += 1
                self.used[m.n] = mid.reset
                self.pending = {
                    "side": s,
                    "signal": now,
                    "stop": mid.second.price,
                    "mid": mid,
                    "inner": best.event,
                    "n": best.n,
                    "middle": m.n,
                    "returns": m.returns,
                    "gaps": m.gaps,
                    "zero": "近轴"
                    if s * z.dea >= 0
                    else "轻穿"
                    if abs(z.dea) <= z.width
                    else "弱穿",
                    "dea": z.dea,
                    "width": z.width,
                    "origin": z.origin,
                    "reason": "持仓中",
                }
