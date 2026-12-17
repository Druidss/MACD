"""Build separate 2022+ momentum archives without touching data/{btc,nq}.

python scripts/momentum_data.py         # append through the last completed candle
python scripts/momentum_data.py --audit # inspect saved archives offline
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import itertools
import json
import math
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

if __package__:
    from . import fetch_btc_history as feeds
else:
    import fetch_btc_history as feeds

OUT = feeds.DATA_DIR.parent / "output" / "momentum" / "data"
START = int(dt.datetime(2022, 1, 1, tzinfo=dt.UTC).timestamp() * 1000)
MINUTE = 60000
DAY = 1440 * MINUTE
STEPS = {
    "1D": DAY,
    "4H": 240 * MINUTE,
    "1H": 60 * MINUTE,
    "15m": 15 * MINUTE,
    "5m": 5 * MINUTE,
    "1m": MINUTE,
}
SERIES = ("BTC_1D", "BTC_1H", "NQ_1D", "NQ_1H", "NQ_5m", "NQ_1m", "NQ_15m", "BTC_15m")


def existing(path):
    if not path.exists():
        return []
    with gzip.open(path, "rt") if path.suffix == ".gz" else path.open() as handle:
        return json.load(handle)


def binance(tf, start, end):
    step = STEPS[tf]

    def page(first):
        args = urlencode(
            {
                "symbol": "BTCUSDT",
                "interval": tf.lower(),
                "startTime": first,
                "endTime": min(first + step * 1000, end) - 1,
                "limit": 1000,
            }
        )
        data = feeds.http_get_json(f"{feeds.BINANCE_BASE}?{args}")
        if not data:
            raise RuntimeError(f"No BTCUSDT {tf} response for {feeds.iso_utc(first)}")
        return [[int(r[0]), *map(float, r[1:6])] for r in data]

    with ThreadPoolExecutor(max_workers=4) as pool:
        for chunk in pool.map(page, range(start, end, step * 1000)):
            yield from chunk


def yahoo(tf, start, end):
    # Yahoo restricts how far back intraday queries may begin.
    limits = {"1m": 29, "5m": 59, "15m": 59, "1H": 729}
    start = max(start, end - DAY * limits.get(tf, 100000))
    if tf == "1m":
        chunk = 6 * DAY
    else:
        chunk = max(end - start, DAY)
    for first in range(start, end, chunk):
        yield from feeds.fetch_yahoo_ohlcv(
            "NQ=F", tf.lower(), first // 1000, min(first + chunk, end) // 1000
        )


def audit(name, rows):
    tf = name.rsplit("_", 1)[1]
    step = STEPS[tf]
    alignment = 30 * MINUTE if name.startswith("NQ") and tf in ("1H", "4H") else step
    if not rows:
        raise ValueError(f"Empty series {name}")
    for t, o, h, l, c, v in rows:
        if (
            t % alignment
            or t < START
            or not all(math.isfinite(x) for x in (o, h, l, c, v))
            or not 0 < l <= min(o, c) <= max(o, c) <= h
            or v < 0
        ):
            raise ValueError(f"Invalid {name} row {feeds.iso_utc(t)} {o} {h} {l} {c} {v}")
    diffs = [(r[0], s[0] - r[0]) for r, s in itertools.pairwise(rows)]
    if any(d <= 0 for t, d in diffs):
        raise ValueError(f"Unordered rows in {name}")
    gaps = [(feeds.iso_utc(t), d // MINUTE) for t, d in diffs if d > step]
    summary = {
        "count": len(rows),
        "first": feeds.iso_utc(rows[0][0]),
        "last": feeds.iso_utc(rows[-1][0]),
        "intervalsLongerThanStep": len(gaps),
        "maxIntervalMinutes": max(d for t, d in diffs) // MINUTE,
    }
    if name.startswith("BTC"):
        summary["gapsAfterUtcMinutes"] = gaps
    print(name, summary, flush=True)
    return summary


def build(name, end, offline):
    symbol, tf = name.split("_")
    path = OUT / (name + ".json.gz")
    if offline:
        return audit(name, existing(path))
    base = feeds.DATA_DIR / symbol.lower() / (name + (".json" if tf == "1D" else ".json.gz"))
    step = STEPS[tf]
    # Keep one extra 15-minute delay cushion for the NQ feed.
    cutoff = end - (15 * MINUTE if symbol == "NQ" else 0)
    saved = {r[0]: r for r in existing(base) + existing(path) if START <= r[0] <= cutoff - step}
    start = max(START, max(saved, default=START) - 2 * step)
    read = binance if symbol == "BTC" else yahoo
    align = step // 2 if name == "NQ_1H" else step
    for row in read(tf, start, cutoff):
        if START <= row[0] <= cutoff - step and not row[0] % align:
            saved[row[0]] = row
    rows = [saved[t] for t in sorted(saved)]
    return save(name, rows)


def save(name, rows):
    path = OUT / (name + ".json.gz")
    summary = audit(name, rows)
    stage = path.with_suffix(".partial")
    with gzip.open(stage, "wt", encoding="utf8", compresslevel=5) as handle:
        json.dump(rows, handle, separators=(",", ":"), allow_nan=False)
    stage.replace(path)
    return summary


def archive(ref, digest):
    url = "https://api.kaggle.com/v1/datasets/download/" + ref
    with urlopen(url, timeout=90) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Kaggle archive changed. Recheck times and prices before importing {ref}")
    return zipfile.ZipFile(io.BytesIO(data))


def tv_bars(source, n):
    with source.open(f"NQ_in_{n}_hour.csv") as raw:
        reader = csv.reader(io.TextIOWrapper(raw))
        next(reader)
        result = []
        for stamp, symbol, *prices in reader:
            if symbol != "CME_MINI:NQ1!":
                raise ValueError(f"Unexpected ticker {symbol}")
            ts = dt.datetime.fromisoformat(stamp).replace(tzinfo=dt.UTC)
            result.append([int(ts.timestamp()) * 1000, *map(float, prices)])
        return result


def fold(rows, start):
    return [
        start,
        rows[0][1],
        max(r[2] for r in rows),
        min(r[3] for r in rows),
        rows[-1][4],
        sum(r[5] for r in rows),
    ]


def early_bars(tv4, cutoff, et):
    # This file uses ET close stamps, and a different adjustment across rolls.
    # Shift each session using ONLY the matching first open, never a later bar.
    ref = {r[0]: r[1] for r in tv4}
    hours = {}
    quarter = []
    part = []
    adjusted = None
    previous = 0
    with (
        archive(
            "tgtanalytics/nq-futures-1min-bar-2022-2025",
            "8d3f157a422636e5b8dda51cc3a3d9209c50cb53f9b279d3e14b627ce59370dc",
        ) as source,
        source.open("Dataset_NQ_1min_2022_2025.csv") as raw,
    ):
        reader = csv.reader(io.TextIOWrapper(raw))
        next(reader)
        for stamp, o, h, l, c, volume, *_ in reader:
            local = dt.datetime.strptime(stamp, "%m/%d/%Y %H:%M").replace(tzinfo=et)
            t = int(local.timestamp()) * 1000 - MINUTE
            if t <= previous:
                raise ValueError("Unordered timestamps in Kaggle archive")
            previous = t
            start15 = t // STEPS["15m"] * STEPS["15m"]
            if part and start15 != part[0][0]:
                quarter.append(fold(part, part[0][0]))
                part = []
            part.append([start15, *map(float, (o, h, l, c, volume))])
            if t >= cutoff:
                continue
            if (local.hour, local.minute) == (18, 1):
                adjusted = ref[t] - float(o)
            if adjusted is None:
                raise ValueError("NQ session has no matching reference")
            start = t // STEPS["1H"] * STEPS["1H"]
            prices = [float(p) + adjusted for p in (o, h, l, c)]
            hours.setdefault(start, []).append([t, *prices, float(volume)])
    # The last 15m slot ends mid-candle in the source.
    return [fold(rows, t) for t, rows in hours.items()], quarter


def session_bars(rows, et):
    # The final normal slot is 14–17 ET. Skip truncated slots across data gaps.
    buckets = {}
    for row in rows:
        t = row[0]
        local = dt.datetime.fromtimestamp(t / 1000, et)
        start = t - ((local.hour - 18) % 4 * 60 + local.minute) * MINUTE
        buckets.setdefault(start, []).append(row)
    for t, slots in buckets.items():
        n = 3 if dt.datetime.fromtimestamp(t / 1000, et).hour == 14 else 4
        if [r[0] for r in slots] == [t + i * STEPS["1H"] for i in range(n)]:
            yield fold(slots, t)


def stitch_nq(rebuild):
    et = ZoneInfo("America/New_York")
    # First session after the final complete TradingView session, 18:00 ET.
    cut = int(dt.datetime(2025, 10, 9, 18, tzinfo=et).timestamp()) * 1000
    history = {}
    for n in (1, 4):
        rows = existing(OUT / f"NQ_full_{n}H.json.gz")
        history[n] = [r for r in rows if r[0] < cut]
    historical = existing(OUT / "NQ_hist_15m.json.gz")
    if rebuild or not all(history.values()) or not historical:
        with archive(
            "youneseloiarm/nasdaq-cme-future-nq",
            "6553691c00bda28eff64bd989e22e35d35afead371435ceda0afea1350285a6c",
        ) as source:
            for n in (1, 4):
                history[n] = [r for r in tv_bars(source, n) if START <= r[0] < cut]
        early, historical = early_bars(history[4], history[1][0][0], et)
        history[1] = early + history[1]
    recent = [r for r in existing(OUT / "NQ_1H.json.gz") if r[0] >= cut]
    return {
        "NQ_hist_15m": save("NQ_hist_15m", historical),
        "NQ_full_1H": save("NQ_full_1H", history[1] + recent),
        "NQ_full_4H": save("NQ_full_4H", history[4] + list(session_bars(recent, et))),
    }


def recent_nq(rebuild):
    path = OUT / "NQ_recent_15m.json.gz"
    if path.exists() and not rebuild:
        return audit("NQ_recent_15m", existing(path))
    url = (
        "https://raw.githubusercontent.com/kfccolonel1/BARS/main/NQ/1min/NQ_1min_continuous.csv.gz"
    )
    with urlopen(url, timeout=90) as response:
        payload = response.read()
    if (
        hashlib.sha256(payload).hexdigest()
        != "77641a522d8aed138505b947e9d7d1d5020bd99ee08688e963a0894812514e66"
    ):
        raise ValueError("BARS changed, recheck raw archive before import")
    bars = []
    part = []
    prev = 0
    with gzip.open(io.BytesIO(payload), "rt", encoding="utf8") as raw:
        reader = csv.reader(raw)
        next(reader)
        for stamp, o, h, l, c, volume, *_ in reader:
            t = int(dt.datetime.fromisoformat(stamp).timestamp()) * 1000
            if t <= prev:
                raise ValueError("Unordered timestamps in BARS")
            prev = t
            start = t // STEPS["15m"] * STEPS["15m"]
            if part and start != part[0][0]:
                bars.append(fold(part, start=part[0][0]))
                part = []
            part.append([start, *map(float, (o, h, l, c)), float(volume or 0)])
    # Last quarter-hour ends in a partial slot, and is intentionally excluded.
    return save("NQ_recent_15m", bars)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rebuild-nq", action="store_true", help="redownload Kaggle and BARS archives for NQ"
    )
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    end = int(time.time() * 1000)
    if not args.audit:
        ZoneInfo("America/New_York")  # Check the timezone database before writing.
    meta = {"requestedAtUtc": feeds.iso_utc(end), "series": {}}
    for ticker in SERIES:
        meta["series"][ticker] = build(ticker, end, args.audit)
    if args.audit:
        for name in ("NQ_full_1H", "NQ_full_4H", "NQ_hist_15m", "NQ_recent_15m"):
            meta["series"][name] = audit(name, existing(OUT / (name + ".json.gz")))
        saved = json.loads((OUT / "coverage.json").read_text(encoding="utf8"))
        if json.loads(json.dumps(meta["series"])) != saved["series"]:
            raise ValueError("Coverage does not match the saved archives")
    else:
        meta["series"].update(stitch_nq(args.rebuild_nq))
        meta["series"]["NQ_recent_15m"] = recent_nq(args.rebuild_nq)
        (OUT / "coverage.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
