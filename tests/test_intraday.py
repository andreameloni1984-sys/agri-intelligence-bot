import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from oracle import intraday


class IndicatorTests(unittest.TestCase):
    def test_watchlist_has_twenty_instruments_and_respects_exclusions(self):
        self.assertEqual(len(intraday.INSTRUMENTS), 20)
        self.assertNotIn("ARGENTO", intraday.INSTRUMENTS)
        self.assertNotIn("EUR/USD", intraday.INSTRUMENTS)
        self.assertNotIn("GBP/USD", intraday.INSTRUMENTS)

    def test_ema_is_aligned_and_seeded_by_simple_average(self):
        values = list(range(1, 11))
        result = intraday.ema(values, 3)
        self.assertEqual(result[:2], [None, None])
        self.assertAlmostEqual(result[2], 2.0)
        self.assertGreater(result[-1], result[-2])

    def test_aggregate_discards_open_candle(self):
        start = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        rows = []
        for minute in range(7):
            rows.append({
                "ts": int((start + timedelta(minutes=minute)).timestamp()),
                "open": 100 + minute, "high": 101 + minute,
                "low": 99 + minute, "close": 100.5 + minute, "volume": 10,
            })
        now = start + timedelta(minutes=6)
        bars = intraday.aggregate(rows, 5, now)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0]["open"], 100)
        self.assertEqual(bars[0]["close"], 104.5)
        self.assertEqual(bars[0]["volume"], 50)

    def test_long_levels_use_structural_stop_and_r_multiples(self):
        bars = [
            {"low": 99.0, "high": 103.0},
            {"low": 98.0, "high": 104.0},
            {"low": 99.5, "high": 102.0},
        ]
        levels = intraday.trade_levels("LONG", 105.0, 3.0, bars)
        self.assertEqual(levels["sl"], 98.0)
        self.assertEqual(levels["risk"], 7.0)
        self.assertEqual(levels["tp1"], 115.5)
        self.assertEqual(levels["tp2"], 119.0)

    def test_short_levels_use_structural_stop(self):
        bars = [
            {"low": 97.0, "high": 101.0},
            {"low": 96.0, "high": 102.0},
            {"low": 98.0, "high": 101.5},
        ]
        levels = intraday.trade_levels("SHORT", 95.0, 3.0, bars)
        self.assertEqual(levels["sl"], 102.0)
        self.assertEqual(levels["tp1"], 84.5)
        self.assertEqual(levels["tp2"], 81.0)

    def test_too_wide_stop_is_rejected(self):
        bars = [{"low": 90.0, "high": 101.0}]
        self.assertIsNone(intraday.trade_levels("LONG", 105.0, 2.0, bars))


class DailyLimitTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch("oracle.storage.DB_PATH", str(Path(directory) / "intraday.sqlite3")))
        self.now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    def candidate(self, symbol, score):
        return {"symbol": symbol, "direction": "LONG", "score": score}

    def test_maximum_three_unique_signals_per_rome_day(self):
        candidates = [self.candidate(f"S{i}", 80 + i) for i in range(5)]
        selected = intraday.reserve_daily_signals(candidates, self.now)
        self.assertEqual(len(selected), 3)
        self.assertEqual([item["symbol"] for item in selected], ["S4", "S3", "S2"])
        self.assertEqual(intraday.reserve_daily_signals(candidates, self.now), [])

    def test_same_symbol_cannot_signal_twice_same_day(self):
        first = intraday.reserve_daily_signals([self.candidate("GC=F", 90)], self.now)
        second = intraday.reserve_daily_signals([self.candidate("GC=F", 95)], self.now)
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])


if __name__ == "__main__":
    unittest.main()
