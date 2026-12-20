"""Incremental local chart refresh. No account, order API or user-supplied URL."""

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import sys
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import redirect_stdout
from itertools import groupby
from zoneinfo import ZoneInfo

if __package__:
    from . import fetch_btc_history as history
else:
    import fetch_btc_history as history


XAU = history.DATA_DIR / "xau"
GOLD_URL = ("https://api.kaggle.com/v1/datasets/download/rescoto/"
            "gold-spot-xauusd-5-minute-ohlc-candles?datasetVersionNumber=1")
GOLD_SHA = "fc6e4f31e57a27dd3c00e3359ff39c7b11e59a0b5094efddc15fd5c215a4f124"
DAILY_URL = ("https://stock2.finance.sina.com.cn/futures/api/json.php/"
             "GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU&source=web")
QUOTE_URL = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD"
DAY = 86_400_000
NY = ZoneInfo("America/New_York")


def check_bar(t, o, h, l, c, volume):
    if not (0 < l <= min(o, c) <= max(o, c) <= h and volume >= 0
            and all(map(math.isfinite, (o, h, l, c, volume)))):
        raise ValueError(f"Invalid OHLCV at {history.iso_utc(t)}")


def aggregate(rows, step):
    def bucket(bar):
        if step == DAY:
            # The Sunday evening gold session belongs to Monday, not a separate daily bar.
            day = dt.datetime.fromtimestamp(bar[0] / 1000, NY) + dt.timedelta(hours=7)
            return int(day.replace(tzinfo=dt.UTC).timestamp()) // 86400 * DAY
        return bar[0] // step * step

    for t, group in groupby(rows, bucket):
        bars = list(group)
        yield [t, bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars), bars[-1][4], 0]


def seed_gold():
    """CC0 spot gold, newest first. Keep bounded yearly files for browser backfills."""
    with urllib.request.urlopen(GOLD_URL, timeout=90) as res:
        raw = res.read(30_000_000)
    if hashlib.sha256(raw).hexdigest() != GOLD_SHA:
        raise ValueError("XAUUSD archive differs from the verified version")
    years, hours = [], []
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        with archive.open("Gold-Spot-XAUUSD-5-Minute-OHLC-Candles.csv") as src:
            reader = csv.reader(io.TextIOWrapper(src, encoding="utf-8"))
            if next(reader) != ["time", "date", "instrument", "granularity", "open", "high", "low", "close"]:
                raise ValueError("Unexpected XAUUSD CSV schema")
            for year, group in groupby(reader, lambda row: row[0][:4]):
                bars = []
                for stamp, date, instrument, tf, *values in group:
                    t = int(dt.datetime.fromisoformat(stamp).timestamp() * 1000)
                    if (instrument != "GOLD" or tf != "5Min" or not stamp.endswith("Z") or stamp[:10] != date
                            or t % 300_000 or (bars and bars[-1][0] <= t)):
                        raise ValueError(f"Invalid gold instrument or time at {stamp}")
                    bar = [t, *map(float, values), 0]
                    check_bar(*bar)
                    bars.append(bar)
                bars.reverse()
                # The vendor repeats Friday's close through the weekend, without tick volume.
                bars = [b for b in bars if b[2] > b[3]]
                years.append(history.write_archive(XAU / f"XAU_5m_{year}.json.gz", bars))
                hours.extend(aggregate(bars, 3_600_000))
    years.reverse()
    hours.sort()
    daily = list(aggregate(hours, DAY))
    # The source ends mid-day. Never represent that last partial day as a full daily candle.
    boundary = daily.pop()[0]
    daily.extend(gold_daily(boundary))
    return {
        "symbol": "XAUUSD", "dailyFrom": history.iso_utc(boundary),
        "note": "Spot XAU/USD. 5m UTC: rescoto (Kaggle v1, CC0); zero-range bars excluded. 1h aggregated, daily 17:00 NY. Daily tail: Sina XAU. No volume.",
        "timeframes": {
            "5": {"parts": years, "startUtc": years[0]["startUtc"], "endUtc": years[-1]["endUtc"],
                  "bars": sum(f["bars"] for f in years)},
            "60": history.write_archive(XAU / "XAU_1H.json.gz", hours),
            "1D": history.write_archive(XAU / "XAU_1D.json", daily),
        },
    }


def gold_daily(since):
    bars = []
    for row in history.http_get_json(DAILY_URL, retries=2, timeout=12):
        t = int(dt.datetime.fromisoformat(row["date"]).replace(tzinfo=dt.UTC).timestamp()) * 1000
        if t < since:
            continue
        bar = [t, *(float(row[k]) for k in ("open", "high", "low", "close")), 0]
        check_bar(*bar)
        if bars and t <= bars[-1][0]:
            raise ValueError("Out-of-order XAU daily bars")
        bars.append(bar)
    if not bars:
        raise ValueError("Sina XAU returned no current daily bars")
    return bars


def gold_quote():
    quotes = history.http_get_json(QUOTE_URL, retries=2, timeout=10)
    feed = next((q for q in quotes if q["topo"] == {"platform": "SwissquoteLtd", "server": "Live5"}), None)
    price = feed and next((q for q in feed["spreadProfilePrices"] if q["spreadProfile"] == "prime"), None)
    if not price or not 0 < price["bid"] <= price["ask"] < math.inf or feed["ts"] <= 0:
        raise ValueError("Invalid Swissquote XAU/USD bid/ask")
    return {"bid": price["bid"], "ask": price["ask"], "time": history.iso_utc(feed["ts"])}


def update_frame(market, tf, interval, days, frame, now):
    path = history.DATA_DIR / frame["file"]
    raw = path.read_bytes()
    previous = json.loads(gzip.decompress(raw) if frame["gzip"] else raw)
    # Re-read the tail: the last stored bar might still have been forming.
    since = previous[-min(3, len(previous))][0]
    if market == "btc":
        step = history.INTERVAL_MS[interval]
        fresh = history.fetch_binance_klines("BTCUSDT", interval, since)
        fresh = [b for b in fresh if b[0] + step <= now * 1000]
    elif market == "nq":
        fresh = history.fetch_nq_series(interval, days, now, since // 1000)
    else:
        fresh = gold_daily(since)
    if not fresh:
        raise ValueError(f"Empty response for {market} {tf}")
    for bar in fresh:
        check_bar(*bar)
    merged = history.deduplicate_sort(previous + fresh)
    if merged == previous:
        return frame
    return {**frame, **history.write_archive(path, merged), "updatedAt": history.iso_utc(now * 1000)}


def refresh(manifest):
    now = int(time.time())
    jobs, errors, changed = {}, {}, []
    specs = [("btc", tf, iv, None) for tf, iv in (("60", "1h"), ("240", "4h"), ("1D", "1d"))]
    specs.extend(("nq", tf, iv, days) for tf, iv, days, _ in history.NQ_ARCHIVES)
    specs.append(("xau", "1D", "1d", None))
    with ThreadPoolExecutor(max_workers=5) as pool:
        for market, tf, interval, days in specs:
            frame = manifest.get(market, {}).get("timeframes", {}).get(tf)
            if not frame:
                errors[f"{market.upper()}:{tf}"] = "Missing archive; initialize historical data first"
                continue
            jobs[pool.submit(update_frame, market, tf, interval, days, frame, now)] = (market, tf)
        if "xau" in manifest:
            jobs[pool.submit(gold_quote)] = ("xau", "quote")
        for future in as_completed(jobs):
            market, tf = jobs[future]
            key = f"{market.upper()}:{tf}"
            try:
                value = future.result()
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, IndexError) as exc:
                errors[key] = str(exc)
                continue
            dest = manifest[market] if tf == "quote" else manifest[market]["timeframes"]
            if tf == "quote" and value["time"] < dest.get("quote", {}).get("time", ""):
                errors[key] = "Swissquote returned an older quote"
                continue
            if dest.get(tf) != value:
                dest[tf] = value
                changed.append(key)
    if changed:
        manifest["updatedAt"] = history.iso_utc(now * 1000)
    return {"checkedAt": history.iso_utc(int(time.time() * 1000)), "changed": sorted(changed), "errors": errors}


def main():
    parser = argparse.ArgumentParser(description="Update local BTC, NQ and XAU charts.")
    parser.add_argument("--seed-gold", action="store_true", help="Build the pinned XAUUSD history once.")
    args = parser.parse_args()
    manifest = json.loads(history.MANIFEST.read_text("utf-8"))
    if args.seed_gold:
        manifest["xau"] = {**manifest.get("xau", {}), **seed_gold()}
        manifest["updatedAt"] = history.iso_utc(int(time.time() * 1000))
        print("XAUUSD:", {tf: f["bars"] for tf, f in manifest["xau"]["timeframes"].items()})
    else:
        with redirect_stdout(sys.stderr):
            result = refresh(manifest)
        print(json.dumps(result))
    history.write_archive_bytes(history.MANIFEST, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode())


if __name__ == "__main__":
    main()
