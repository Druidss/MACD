"""Local-only read-only SPX market data bridge for the MACD Vite dashboard.
Run after signing in to IB Gateway (IB API mode, Read-Only API).
No orders, account persistence, login credentials, or public network listener.
"""
import argparse
import json
import math
import time
from datetime import datetime, date, time as wall_time, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo
from ib_async import IB, Index, StartupFetch

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
MINUTE = 60_000
FRAMES = {"1", "2", "3", "5", "8", "10", "15", "20", "30", "45", "90", "60", "120",
          "180", "240", "360", "480", "720", "960", "1080",
          "1D", "2D", "3D", "4D", "5D", "6D", "7D", "8D", "10D", "15D",
          "30D", "60D", "1W", "1M"}
SETTINGS = {"1": ("1 min", "1 W"), "5": ("5 mins", "1 M"),
            "30": ("30 mins", "6 M"), "60": ("1 hour", "1 Y"), "1D": ("1 day", "10 Y")}
CONTRACT = Index("SPX", "CBOE", "USD", conId=416904)
ib = IB()
cache = {}
quote = {"mode":"unknown", "checked":0, "last":None}
gateway_port = 4003

def ts(d):
    if isinstance(d, datetime):
        return int((d if d.tzinfo else d.replace(tzinfo=NY)).timestamp() * 1000)
    if isinstance(d, date):
        return int(datetime.combine(d, wall_time(9,30), NY).timestamp() * 1000)
    raise ValueError("Unexpected IBKR bar date")

def base_for(tf):
    if tf.endswith(("D","W","M")): return "1D"
    n = int(tf)
    return "60" if n % 60 == 0 else "30" if n % 30 == 0 else "5" if n % 5 == 0 else "1"

def aggregate(rows, tf):
    out = []
    groups = {}
    daily_seq = -1
    last_day = None
    for b in rows:
        local = datetime.fromtimestamp(b["time"]/1000, NY)
        day = local.date()
        start = datetime.combine(day, wall_time(9,30), NY)
        if tf.endswith("D"):
            if day != last_day: daily_seq += 1
            last_day = day
            key = ("d", daily_seq // int(tf[:-1]))
        elif tf == "1W":
            iso = day.isocalendar()
            key = ("w", iso.year, iso.week)
        elif tf == "1M":
            key = ("m", day.year, day.month)
        else:
            elapsed = int((local-start).total_seconds() // 60)
            if elapsed < 0 or elapsed >= 390: continue
            key = (day, elapsed // int(tf))
        if key not in groups:
            c = dict(b)
            if tf.isdigit():
                c["time"] = int(start.timestamp()*1000) + key[1]*int(tf)*MINUTE
            groups[key] = c
            out.append(c)
        else:
            c = groups[key]
            c["high"] = max(c["high"], b["high"])
            c["low"] = min(c["low"], b["low"])
            c["close"] = b["close"]
    return out

def ensure_connection():
    if not ib.isConnected():
        ib.connect("127.0.0.1", gateway_port, clientId=66, timeout=5,
                   readonly=True, fetchFields=StartupFetch(0))
        ib.reqMarketDataType(1)

def quote_status():
    if time.monotonic() - quote["checked"] < 60:
        return quote
    ticker = ib.reqMktData(CONTRACT, "", False, False)
    try:
        ib.sleep(2.5)
        last = float(ticker.last)
        mode = {1:"live", 2:"frozen", 3:"delayed", 4:"delayed-frozen"}.get(ticker.marketDataType,"unknown")
        if not math.isfinite(last) or last <= 0:
            mode, last = "unknown", None
        quote.update(mode=mode, checked=time.monotonic(), last=last)
    finally:
        ib.cancelMktData(CONTRACT)
    return quote

def get_base(base):
    old = cache.get(base)
    if old and time.monotonic() - old["checked"] < 25:
        return old
    try:
        ensure_connection()
        try: q = quote_status()
        except Exception: q = {"mode":"unknown", "last":None}
        size, long_duration = SETTINGS[base]
        duration = ("2 D" if base != "1D" else "10 D") if old else long_duration
        raw = ib.reqHistoricalData(CONTRACT, "", duration, size, "TRADES",
                                   useRTH=True, formatDate=2, timeout=35)
        if not raw:
            raise RuntimeError("IBKR returned no bars; check SPX data subscription and API permissions")
        rows = {b["time"]: b for b in (old["rows"] if old else [])}
        for b in raw:
            vals = list(map(float, (b.open,b.high,b.low,b.close)))
            if not all(math.isfinite(v) and v > 0 for v in vals): continue
            t = ts(b.date)
            rows[t] = dict(zip(("time","open","high","low","close","volume"),(t,*vals,0)))
        out = sorted(rows.values(),key=lambda x:x["time"])
        if not out: raise RuntimeError("No valid SPX bars")
        result = {"rows":out, "checked": time.monotonic(), "fetchedAt":datetime.now(UTC).isoformat(),
                  "stale":False, "quoteMode":q["mode"], "lastQuote":q["last"]}
        cache[base] = result
        return result
    except Exception as e:
        if old:
            old = {**old, "checked":time.monotonic(), "stale":True, "error":str(e)}
            cache[base] = old
            return old
        raise

class Handler(BaseHTTPRequestHandler):
    def reply(self, body, status=200):
        data = json.dumps(body,allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.headers.get("Host","").split(":")[0] not in ("127.0.0.1","localhost"):
            return self.reply({"error":"local only"},403)
        p = urlparse(self.path)
        if p.path == "/api/ibkr/health":
            return self.reply({"service":"SPX readonly", "gatewayConnected":ib.isConnected(),
                               "gatewayPort":gateway_port, "dataStatus":"verified only after bars arrive"})
        if p.path != "/api/ibkr/bars":
            return self.reply({"error":"not found"},404)
        tf = parse_qs(p.query).get("timeframe",["5"])[0].upper()
        if tf not in FRAMES: return self.reply({"error":"unsupported timeframe"},400)
        try:
            base = base_for(tf)
            info = get_base(base)
            bars = aggregate(info["rows"],tf)
            self.reply({"symbol":"SPX","exchange":"CBOE","source":"IBKR Gateway",
                        "fetchedAt":info["fetchedAt"],"stale":info["stale"],
                        "error":info.get("error"),"quoteMode":info.get("quoteMode","unknown"),"lastQuote":info.get("lastQuote"),"bars":bars})
        except Exception as e:
            self.reply({"error":str(e),"hint":"Log into IB Gateway and enable Read-Only API on port "+str(gateway_port)},503)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--gateway-port",type=int,choices=[4001,4002,4003,7496,7497],default=4003)
    args = p.parse_args()
    gateway_port = args.gateway_port
    print("Local SPX market bridge http://127.0.0.1:8765; gateway port",gateway_port,flush=True)
    HTTPServer(("127.0.0.1",8765),Handler).serve_forever()
