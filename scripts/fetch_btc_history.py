#!/usr/bin/env python3
"""
Fetch and stitch full-timeline historical OHLCV data for BTC and NQ=F
into compact GitHub-friendly JSON / GZIP-JSON files under data/.

Data provenance:
  BTC 1D:
    - Genesis block metadata: 2009-01-03T18:15:05Z (pre-market $0 era)
    - 2010-08-18 .. 2014-09-16: Blockchain.com daily USD market price
    - 2014-09-17 .. 2017-08-16: Yahoo Finance BTC-USD daily OHLCV
    - 2017-08-17 .. present:    Binance BTCUSDT spot 1d OHLCV
  BTC 4H / 1H:
    - 2017-08-17 .. present:    Binance BTCUSDT spot 4h / 1h OHLCV
  NQ=F (CME E-mini Nasdaq-100 Futures, delayed free feed):
    - 2000-09-18 .. present:    Yahoo Finance NQ=F 1d OHLCV
    - Last ~730 days:           Yahoo Finance NQ=F 1h OHLCV
    - Rolling intraday windows:  Yahoo Finance NQ=F 1m, 2m, 5m and 15m OHLCV
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import math
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
BTC_DIR = DATA_DIR / "btc"
NQ_DIR = DATA_DIR / "nq"
ES_DIR = DATA_DIR / "es"
LOCAL_NQ_DIR = ROOT / "web" / "nq-local"
MANIFEST = DATA_DIR / "manifest.json"

# Chart resolution, Yahoo interval, lookback days, filename.
NQ_ARCHIVES = (
    ("1D", "1d", None, "NQ_1D.json"),
    ("60", "1h", 730, "NQ_1H.json.gz"),
    ("15", "15m", 60, "NQ_15m.json.gz"),
    ("5", "5m", 60, "NQ_5m.json.gz"),
    ("2", "2m", 60, "NQ_2m.json.gz"),
    ("1", "1m", 30, "NQ_1m.json.gz"),
)
# Early-close hourly sessions can start on the half hour.
NQ_ALIGNMENT = {"1m": 60, "2m": 120, "5m": 300, "15m": 900, "1h": 1800}

# ES uses the same Yahoo grid. Yahoo serves 5m only for the last 60 days and 1h for the last 730 days.
ES_ARCHIVES = (
    ("1D", "1d", None, "ES_1D.json"),
    ("60", "1h", 730, "ES_1H.json.gz"),
    ("15", "15m", 60, "ES_15m.json.gz"),
    ("5", "5m", 60, "ES_5m.json.gz"),
)
ES_DEFAULT_SINCE = "2026-01-01"
YAHOO_FUTURES = ("NQ=F", "ES=F")

BINANCE_BASE = "https://data-api.binance.vision/api/v3/klines"
BLOCKCHAIN_URL = "https://api.blockchain.info/charts/market-price?timespan=all&format=json&sampled=false"
YAHOO_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"

BINANCE_BTC_START_MS = 1502928000000  # 2017-08-17T00:00:00Z
YAHOO_BTC_START_SEC = 1410912000      # 2014-09-17T00:00:00Z


def http_get_json(url: str, retries: int = 4, timeout: int = 25) -> Any:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            last_err = exc
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Failed GET {url}: {last_err}")


def round_price(val: float) -> float:
    if val >= 100:
        return round(val, 2)
    if val >= 1:
        return round(val, 4)
    return round(val, 6)


def round_vol(val: float) -> float:
    if not math.isfinite(val) or val < 0:
        return 0.0
    return round(val, 3)


def iso_utc(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


INTERVAL_MS = {
    "1d": 86_400_000,
    "4h": 14_400_000,
    "1h": 3_600_000,
}


def fetch_binance_klines(symbol: str, interval: str, start_ms: int) -> list[list[float]]:
    now_ms = int(time.time() * 1000)
    step_ms = INTERVAL_MS[interval]
    chunk_span = step_ms * 1000
    windows: list[tuple[int, int]] = []
    cur = start_ms
    while cur < now_ms:
        end = min(cur + chunk_span - 1, now_ms)
        windows.append((cur, end))
        cur = end + 1

    def fetch_window(win: tuple[int, int]) -> list[list[float]]:
        s_ms, e_ms = win
        params = urllib.parse.urlencode({
            "symbol": symbol,
            "interval": interval,
            "startTime": s_ms,
            "endTime": e_ms,
            "limit": 1000,
        })
        rows = http_get_json(f"{BINANCE_BASE}?{params}")
        out: list[list[float]] = []
        for r in rows or []:
            t_ms = int(r[0])
            o, h, l, c, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
            if not (o > 0 and h > 0 and l > 0 and c > 0):
                continue
            out.append([t_ms, round_price(o), round_price(h), round_price(l), round_price(c), round_vol(v)])
        return out

    bars: list[list[float]] = []
    done = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(fetch_window, w) for w in windows]
        for f in as_completed(futs):
            bars.extend(f.result())
            done += 1
            if done % 20 == 0 or done == len(windows):
                print(f"  [{symbol} {interval}] {done}/{len(windows)} chunks ({len(bars):,} bars)", flush=True)

    return deduplicate_sort(bars)


def fetch_blockchain_early_daily(end_sec_exclusive: int) -> tuple[list[list[float]], dict[str, Any]]:
    data = http_get_json(BLOCKCHAIN_URL)
    values = data.get("values", [])
    genesis_ms = int(values[0]["x"]) * 1000 if values else 1230940800000

    bars: list[list[float]] = []
    prev_close: float | None = None
    pre_market_days = 0

    for pt in values:
        ts_sec = int(pt["x"])
        price = float(pt["y"])
        if ts_sec >= end_sec_exclusive:
            break
        if price <= 0:
            pre_market_days += 1
            continue
        # Align to UTC midnight
        day_ms = (ts_sec // 86400) * 86400 * 1000
        o = prev_close if prev_close is not None else price
        h = max(o, price)
        l = min(o, price)
        bars.append([day_ms, round_price(o), round_price(h), round_price(l), round_price(price), 0.0])
        prev_close = price

    meta = {
        "genesisUtc": iso_utc(genesis_ms),
        "preMarketZeroDays": pre_market_days,
        "earlyBars": len(bars),
    }
    return deduplicate_sort(bars), meta


def fetch_yahoo_ohlcv(symbol: str, interval: str, period1: int, period2: int) -> list[list[float]]:
    encoded = urllib.parse.quote(symbol, safe="")
    url = f"{YAHOO_BASE}/{encoded}?period1={period1}&period2={period2}&interval={interval}&includePrePost=false"
    payload = http_get_json(url)
    result = payload.get("chart", {}).get("result")
    if not result:
        raise RuntimeError(f"Yahoo {symbol} {interval} returned no result: {payload.get('chart', {}).get('error')}")
    r0 = result[0]
    meta = r0.get("meta", {})
    if symbol in YAHOO_FUTURES and (meta.get("symbol") != symbol or meta.get("dataGranularity") != interval):
        raise ValueError(f"Expected Yahoo {symbol} {interval}, got {meta.get('symbol')} {meta.get('dataGranularity')}")
    timestamps = r0.get("timestamp") or []
    quote = (r0.get("indicators", {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    bars: list[list[float]] = []
    for i, ts in enumerate(timestamps):
        # Yahoo also appends a latest-price snapshot, even on some historical pages.
        if not period1 <= ts < period2:
            continue
        if symbol in YAHOO_FUTURES and interval in NQ_ALIGNMENT and ts % NQ_ALIGNMENT[interval]:
            continue
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        c = closes[i] if i < len(closes) else None
        v = volumes[i] if i < len(volumes) else 0.0
        if o is None or h is None or l is None or c is None:
            continue
        o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
        if not (o_f > 0 and h_f > 0 and l_f > 0 and c_f > 0):
            continue
        t_ms = int(ts) * 1000
        if interval == "1d":
            t_ms = (int(ts) // 86400) * 86400 * 1000
        v_f = float(v) if v is not None else 0.0
        bars.append([t_ms, round_price(o_f), round_price(h_f), round_price(l_f), round_price(c_f), round_vol(v_f)])

    return deduplicate_sort(bars)


def deduplicate_sort(bars: list[list[float]]) -> list[list[float]]:
    by_time: dict[int, list[float]] = {}
    for b in bars:
        by_time[int(b[0])] = b
    return [by_time[k] for k in sorted(by_time.keys())]


def write_archive_bytes(path: Path, data: bytes) -> int:
    if path.is_file() and path.read_bytes() == data:
        return len(data)
    # The chart can be reading an archive during a refresh. Never truncate the served file.
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    pending = Path(temp.name)
    try:
        with temp:
            temp.write(data)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    return len(data)


def write_dataset(path: Path, bars: list[list[float]], gzipped: bool) -> int:
    raw = json.dumps(bars, separators=(",", ":")).encode("utf-8")
    return write_archive_bytes(path, gzip.compress(raw, compresslevel=9, mtime=0) if gzipped else raw)


def fetch_nq_series(interval: str, days: int | None, now_sec: int, since: int | None = None,
                    symbol: str = "NQ=F") -> list[list[float]]:
    earliest = 946684800 if days is None else now_sec - days * 86400 + 120
    cursor = earliest if days is None else (earliest // 3600 + 1) * 3600
    if since is not None:
        cursor = max(cursor, since)
    rows: list[list[float]] = []
    while cursor < now_sec:
        end = min(cursor + 7 * 86400 - 60, now_sec) if interval == "1m" else now_sec
        # Yahoo can zero the first volume of a page. Request a leading observation where possible.
        start = max(earliest, cursor - NQ_ALIGNMENT.get(interval, 0))
        page = fetch_yahoo_ohlcv(symbol, interval, start, end)
        rows.extend(row for row in page if row[0] >= cursor * 1000)
        cursor = end
    if not rows:
        raise RuntimeError(f"No {symbol} {interval} candles returned; not replacing the archive")
    return rows


def read_nq_seconds(path: Path) -> list[list[float]]:
    bars: list[list[float]] = []
    now_ms = int(time.time() * 1000)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = ("time_ms", "open", "high", "low", "close", "volume")
        if not set(columns).issubset(reader.fieldnames or []):
            raise ValueError(f"Expected NQ 1s CSV columns: {','.join(columns)}")
        for row in reader:
            try:
                ts = int(row["time_ms"])
                o, h, l, c, v = (float(row[key]) for key in columns[1:])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid NQ 1s CSV fields at line {reader.line_num}") from exc
            if (not 946684800000 <= ts <= now_ms or ts % 1000 or (bars and ts <= bars[-1][0])
                    or not all(math.isfinite(x) for x in (o, h, l, c, v))
                    or not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0):
                raise ValueError(f"Invalid or out-of-order NQ 1s bar at line {reader.line_num}")
            bars.append([ts, o, h, l, c, v])
    if not bars:
        raise ValueError("NQ 1s CSV contains no candles")
    return bars


def write_archive(path: Path, bars: list[list[float]]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    compressed = path.suffix == ".gz"
    return {
        "file": f"{path.parent.name}/{path.name}",
        "gzip": compressed,
        "bars": len(bars),
        "startUtc": iso_utc(int(bars[0][0])),
        "endUtc": iso_utc(int(bars[-1][0])),
        "bytes": write_dataset(path, bars, gzipped=compressed),
    }


def update_nq(manifest: dict[str, Any], now_sec: int) -> None:
    datasets: dict[str, tuple[Path, list[list[float]]]] = {}
    for tf, interval, days, filename in NQ_ARCHIVES:
        print(f"Fetching NQ=F {interval}...", flush=True)
        fresh = fetch_nq_series(interval, days, now_sec)
        path = NQ_DIR / filename
        # Only this review cache is the same unadjusted Yahoo series, not BARS.
        seed = ROOT / "output" / "momentum" / "data" / "NQ_dyn_15m.json.gz" if tf == "15" and not path.exists() else path
        if days and seed.exists():
            # Preserve real observations outside the rolling window, but not old off-grid quotes.
            previous = json.loads(gzip.decompress(seed.read_bytes()))
            aligned = [r for r in previous if r[0] % (NQ_ALIGNMENT[interval] * 1000) == 0]
            if fresh[0][5] == 0:
                fresh[0] = next((r for r in aligned if r[:5] == fresh[0][:5]), fresh[0])
            fresh = deduplicate_sort(aligned + fresh)
        datasets[tf] = (path, fresh)

    frames = {}
    for tf, (path, bars) in datasets.items():
        frames[tf] = write_archive(path, bars)
        print(f"  NQ {tf}: {len(bars):,} bars ({frames[tf]['startUtc']} .. {frames[tf]['endUtc']})")
    manifest["nq"] = {
        "symbol": "NQ1!",
        "note": "CME E-mini Nasdaq-100 Futures. Yahoo Finance NQ=F delayed archives; optional 1s from local CSV. Not a live CME feed.",
        "timeframes": frames,
    }
    manifest["updatedAt"] = iso_utc(int(time.time() * 1000))
    write_archive_bytes(MANIFEST, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def update_es(manifest: dict[str, Any], now_sec: int, since_sec: int) -> None:
    """Refresh the Yahoo ES=F archives, keeping earlier rolling-window observations."""
    since_ms = since_sec * 1000
    frames = {}
    for tf, interval, days, filename in ES_ARCHIVES:
        print(f"Fetching ES=F {interval}...", flush=True)
        fresh = fetch_nq_series(interval, days, now_sec, since_sec, symbol="ES=F")
        path = ES_DIR / filename
        if path.exists():
            raw = path.read_bytes()
            previous = json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)
            if interval in NQ_ALIGNMENT:
                previous = [r for r in previous if r[0] % (NQ_ALIGNMENT[interval] * 1000) == 0]
            # Yahoo can zero the first volume of a page; keep the earlier observation when prices match.
            if fresh[0][5] == 0:
                fresh[0] = next((r for r in previous if r[:5] == fresh[0][:5]), fresh[0])
            fresh = deduplicate_sort(previous + fresh)
        bars = [r for r in fresh if r[0] >= since_ms]
        frames[tf] = write_archive(path, bars)
        print(f"  ES {tf}: {len(bars):,} bars ({frames[tf]['startUtc']} .. {frames[tf]['endUtc']})")
    manifest["es"] = {
        "symbol": "ES1!",
        "note": "CME E-mini S&P 500 Futures. Yahoo Finance ES=F delayed archives from "
                f"{iso_utc(since_ms)[:10]}; Yahoo serves 5m for the last 60 days and 1h for the last 730 days only. Not a live CME feed.",
        "timeframes": frames,
    }
    manifest["updatedAt"] = iso_utc(int(time.time() * 1000))
    write_archive_bytes(MANIFEST, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh the BTC / NQ chart archives.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--nq-only", action="store_true", help="Refresh only the Yahoo NQ archives.")
    group.add_argument("--es-only", action="store_true", help="Refresh only the Yahoo ES archives.")
    group.add_argument("--nq-1s-csv", type=Path, help="Import an authorized NQ 1s OHLCV CSV locally, without downloading.")
    parser.add_argument("--es-since", default=ES_DEFAULT_SINCE, metavar="YYYY-MM-DD",
                        help="First UTC day kept in the ES archives (default: %(default)s).")
    args = parser.parse_args()
    if args.nq_1s_csv:
        # Vite copies data/ into public builds. Keep licensed imports and their metadata separate.
        frame = write_archive(LOCAL_NQ_DIR / "NQ_1s.json.gz", read_nq_seconds(args.nq_1s_csv))
        write_archive_bytes(LOCAL_NQ_DIR / "metadata.json", (json.dumps(frame, indent=2) + "\n").encode("utf-8"))
        print(f"Local NQ 1s: {frame['bars']:,} bars ({frame['startUtc']} .. {frame['endUtc']})")
        return
    if args.nq_only:
        update_nq(json.loads(MANIFEST.read_text(encoding="utf-8")), int(time.time()))
        return
    if args.es_only:
        since = dt.datetime.fromisoformat(args.es_since).replace(tzinfo=dt.timezone.utc)
        ES_DIR.mkdir(parents=True, exist_ok=True)
        update_es(json.loads(MANIFEST.read_text(encoding="utf-8")), int(time.time()), int(since.timestamp()))
        return

    BTC_DIR.mkdir(parents=True, exist_ok=True)

    print("1/5 Fetching BTC early daily timeline (2009 genesis / 2010-2014 Blockchain.com)...")
    btc_early_1d, early_meta = fetch_blockchain_early_daily(YAHOO_BTC_START_SEC)
    print(f"    -> {len(btc_early_1d)} bars ({iso_utc(int(btc_early_1d[0][0]))} .. {iso_utc(int(btc_early_1d[-1][0]))})")

    print("2/5 Fetching BTC mid daily OHLCV (2014-09-17 .. 2017-08-16 Yahoo BTC-USD)...")
    btc_mid_1d = fetch_yahoo_ohlcv("BTC-USD", "1d", YAHOO_BTC_START_SEC, BINANCE_BTC_START_MS // 1000)
    btc_mid_1d = [b for b in btc_mid_1d if int(b[0]) < BINANCE_BTC_START_MS]
    print(f"    -> {len(btc_mid_1d)} bars ({iso_utc(int(btc_mid_1d[0][0]))} .. {iso_utc(int(btc_mid_1d[-1][0]))})")

    print("3/5 Fetching BTC Binance spot 1D, 4H, 1H (2017-08-17 .. present)...")
    btc_bin_1d = fetch_binance_klines("BTCUSDT", "1d", BINANCE_BTC_START_MS)
    btc_bin_4h = fetch_binance_klines("BTCUSDT", "4h", BINANCE_BTC_START_MS)
    btc_bin_1h = fetch_binance_klines("BTCUSDT", "1h", BINANCE_BTC_START_MS)
    print(f"    -> 1D: {len(btc_bin_1d)} | 4H: {len(btc_bin_4h)} | 1H: {len(btc_bin_1h)}")

    btc_full_1d = deduplicate_sort(btc_early_1d + btc_mid_1d + btc_bin_1d)
    sz_btc_1d = write_dataset(BTC_DIR / "BTC_1D.json", btc_full_1d, gzipped=False)
    sz_btc_4h = write_dataset(BTC_DIR / "BTC_4H.json.gz", btc_bin_4h, gzipped=True)
    sz_btc_1h = write_dataset(BTC_DIR / "BTC_1H.json.gz", btc_bin_1h, gzipped=True)

    print("4/5 Preparing the archive manifest...")
    manifest = {
        "format": "[time_ms, open, high, low, close, volume]",
        "btc": {
            "symbol": "BTCUSDT",
            "genesisUtc": early_meta["genesisUtc"],
            "preMarketZeroDays": early_meta["preMarketZeroDays"],
            "timeframes": {
                "1D": {
                    "file": "btc/BTC_1D.json",
                    "gzip": False,
                    "bars": len(btc_full_1d),
                    "startUtc": iso_utc(int(btc_full_1d[0][0])),
                    "endUtc": iso_utc(int(btc_full_1d[-1][0])),
                    "bytes": sz_btc_1d,
                    "provenance": [
                        {"range": "2009-01-03 .. 2010-08-17", "source": "Bitcoin Genesis (pre-market $0)"},
                        {"range": "2010-08-18 .. 2014-09-16", "source": "Blockchain.com USD market price"},
                        {"range": "2014-09-17 .. 2017-08-16", "source": "Yahoo Finance BTC-USD OHLCV"},
                        {"range": "2017-08-17 .. present", "source": "Binance BTCUSDT spot 1d OHLCV"},
                    ],
                },
                "240": {
                    "file": "btc/BTC_4H.json.gz",
                    "gzip": True,
                    "bars": len(btc_bin_4h),
                    "startUtc": iso_utc(int(btc_bin_4h[0][0])),
                    "endUtc": iso_utc(int(btc_bin_4h[-1][0])),
                    "bytes": sz_btc_4h,
                    "provenance": [{"range": "2017-08-17 .. present", "source": "Binance BTCUSDT spot 4h OHLCV"}],
                },
                "60": {
                    "file": "btc/BTC_1H.json.gz",
                    "gzip": True,
                    "bars": len(btc_bin_1h),
                    "startUtc": iso_utc(int(btc_bin_1h[0][0])),
                    "endUtc": iso_utc(int(btc_bin_1h[-1][0])),
                    "bytes": sz_btc_1h,
                    "provenance": [{"range": "2017-08-17 .. present", "source": "Binance BTCUSDT spot 1h OHLCV"}],
                },
            },
        },
    }
    print("5/5 Updating the NQ=F daily, hourly and minute archives...")
    if MANIFEST.is_file():
        previous = json.loads(MANIFEST.read_text(encoding="utf-8"))
        if "xau" in previous:
            manifest["xau"] = previous["xau"]
        if "es" in previous:
            manifest["es"] = previous["es"]
    update_nq(manifest, int(time.time()))
    print("Done! Summary:")
    print(f"  BTC 1D: {len(btc_full_1d):,} bars ({sz_btc_1d/1024:.1f} KB)")
    print(f"  BTC 4H: {len(btc_bin_4h):,} bars ({sz_btc_4h/1024:.1f} KB gz)")
    print(f"  BTC 1H: {len(btc_bin_1h):,} bars ({sz_btc_1h/1024:.1f} KB gz)")


if __name__ == "__main__":
    main()
