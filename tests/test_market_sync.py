import gzip
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import market_sync as sync


class MarketSyncTests(unittest.TestCase):
    def test_gold_ignores_flat_copies_and_groups_the_new_year_session_before_daily_handoff(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("Gold-Spot-XAUUSD-5-Minute-OHLC-Candles.csv", (
                "time,date,instrument,granularity,open,high,low,close\n"
                "2024-01-02T03:00:00Z,2024-01-02,GOLD,5Min,12,13,11,12\n"
                "2024-01-01T01:00:00Z,2024-01-01,GOLD,5Min,11,14,10,12\n"
                "2023-12-31T22:00:00Z,2023-12-31,GOLD,5Min,10,12,9,11\n"
                "2023-12-30T12:00:00Z,2023-12-30,GOLD,5Min,10,10,10,10\n"
                "2023-12-29T20:00:00Z,2023-12-29,GOLD,5Min,9,11,8,10\n"
            ))
        tail = [{"date": "2024-01-02", "open": 12, "high": 18, "low": 10, "close": 17}]
        with (tempfile.TemporaryDirectory() as tmp, patch.object(sync, "XAU", Path(tmp)),
              patch.object(sync, "GOLD_SHA", hashlib.sha256(data.getvalue()).hexdigest()),
              patch.object(sync.urllib.request, "urlopen", return_value=io.BytesIO(data.getvalue())),
              patch.object(sync.history, "http_get_json", return_value=tail)):
            manifest = sync.seed_gold()
            self.assertEqual(manifest["timeframes"]["5"]["bars"], 4)
            daily = json.loads((Path(tmp) / "XAU_1D.json").read_text())
            self.assertEqual([sync.history.iso_utc(b[0])[:10] for b in daily], ["2023-12-29", "2024-01-01", "2024-01-02"])
            self.assertEqual(daily[1][1:], [10, 14, 9, 12, 0])
            self.assertEqual(daily[-1][1:], [12, 18, 10, 17, 0])

    def test_incremental_update_preserves_history_and_rejects_invalid_or_partial_bars(self):
        rows = [[i * 3_600_000, 10, 14, 8, 10, 5] for i in range(5)]
        with (tempfile.TemporaryDirectory() as tmp, patch.object(sync.history, "DATA_DIR", Path(tmp)),
              patch.object(sync.history, "fetch_binance_klines") as fetch):
            path = Path(tmp) / "btc" / "hour.json.gz"
            frame = sync.history.write_archive(path, rows[:3])
            fetch.return_value = [rows[2][:4] + [11, 5], *rows[3:]]
            updated = sync.update_frame("btc", "60", "1h", None, frame, 4 * 3600)
            raw = path.read_bytes()
            self.assertEqual(json.loads(gzip.decompress(raw)), rows[:2] + fetch.return_value[:2])
            self.assertEqual(sync.update_frame("btc", "60", "1h", None, updated, 4 * 3600), updated)
            fetch.return_value = [rows[3][:4] + [20, 1]]
            with self.assertRaisesRegex(ValueError, "Invalid OHLCV"):
                sync.update_frame("btc", "60", "1h", None, updated, 4 * 3600)
            self.assertEqual(path.read_bytes(), raw)

    def test_one_source_can_advance_without_overwriting_a_failed_source_or_newer_quote(self):
        manifest = {"nq": {"timeframes": {"15": {"bars": 10}}},
                    "xau": {"timeframes": {"1D": {"bars": 4}}, "quote": {"time": "2026-12-18T22:00:00Z"}}}

        def update(market, tf, interval, days, frame, now):
            if market == "xau":
                raise RuntimeError("daily unavailable")
            return {"bars": frame["bars"] + 1}

        with (patch.object(sync, "update_frame", side_effect=update),
              patch.object(sync, "gold_quote", return_value={"time": "2026-12-17T22:00:00Z"})):
            result = sync.refresh(manifest)
        self.assertEqual(result["changed"], ["NQ:15"])
        self.assertEqual(manifest["nq"]["timeframes"]["15"]["bars"], 11)
        self.assertEqual(manifest["xau"]["timeframes"]["1D"]["bars"], 4)
        self.assertEqual(manifest["xau"]["quote"]["time"], "2026-12-18T22:00:00Z")
        self.assertIn("older", result["errors"]["XAU:quote"])
        self.assertEqual(result["errors"]["XAU:1D"], "daily unavailable")
