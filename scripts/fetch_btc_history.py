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
    - Last ~720 days:           Yahoo Finance NQ=F 1h OHLCV
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import math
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
        except Exception as exc:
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
        return []
    r0 = result[0]
    timestamps = r0.get("timestamp") or []
    quote = (r0.get("indicators", {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    bars: list[list[float]] = []
    for i, ts in enumerate(timestamps):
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


def write_dataset(path: Path, bars: list[list[float]], gzipped: bool) -> int:
    raw = json.dumps(bars, separators=(",", ":")).encode("utf-8")
    if gzipped:
        with gzip.open(path, "wb", compresslevel=9) as fh:
            fh.write(raw)
    else:
        path.write_bytes(raw)
    return path.stat().st_size


def main() -> None:
    BTC_DIR.mkdir(parents=True, exist_ok=True)
    NQ_DIR.mkdir(parents=True, exist_ok=True)
    now_sec = int(time.time())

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

    print("4/5 Fetching NQ=F (CME E-mini Nasdaq-100 Futures) 1D (2000 .. present) & 1H (~2y)...")
    nq_1d = fetch_yahoo_ohlcv("NQ=F", "1d", 946684800, now_sec)
    nq_1h = fetch_yahoo_ohlcv("NQ=F", "1h", now_sec - 720 * 86400, now_sec)
    sz_nq_1d = write_dataset(NQ_DIR / "NQ_1D.json", nq_1d, gzipped=False)
    sz_nq_1h = write_dataset(NQ_DIR / "NQ_1H.json.gz", nq_1h, gzipped=True)
    print(f"    -> NQ 1D: {len(nq_1d)} | NQ 1H: {len(nq_1h)}")

    print("5/5 Writing data/manifest.json...")
    manifest = {
        "updatedAt": iso_utc(int(time.time() * 1000)),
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
        "nq": {
            "symbol": "NQ1!",
            "note": "CME E-mini Nasdaq-100 Futures via Yahoo Finance (NQ=F). Free delayed/EOD feed; CME real-time requires paid market-data license.",
            "timeframes": {
                "1D": {
                    "file": "nq/NQ_1D.json",
                    "gzip": False,
                    "bars": len(nq_1d),
                    "startUtc": iso_utc(int(nq_1d[0][0])) if nq_1d else "",
                    "endUtc": iso_utc(int(nq_1d[-1][0])) if nq_1d else "",
                    "bytes": sz_nq_1d,
                },
                "60": {
                    "file": "nq/NQ_1H.json.gz",
                    "gzip": True,
                    "bars": len(nq_1h),
                    "startUtc": iso_utc(int(nq_1h[0][0])) if nq_1h else "",
                    "endUtc": iso_utc(int(nq_1h[-1][0])) if nq_1h else "",
                    "bytes": sz_nq_1h,
                },
            },
        },
    }
    (DATA_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Done! Summary:")
    print(f"  BTC 1D: {len(btc_full_1d):,} bars ({sz_btc_1d/1024:.1f} KB)")
    print(f"  BTC 4H: {len(btc_bin_4h):,} bars ({sz_btc_4h/1024:.1f} KB gz)")
    print(f"  BTC 1H: {len(btc_bin_1h):,} bars ({sz_btc_1h/1024:.1f} KB gz)")
    print(f"  NQ  1D: {len(nq_1d):,} bars ({sz_nq_1d/1024:.1f} KB)")
    print(f"  NQ  1H: {len(nq_1h):,} bars ({sz_nq_1h/1024:.1f} KB gz)")


if __name__ == "__main__":
    main()
