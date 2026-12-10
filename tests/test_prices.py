import unittest
from datetime import datetime, timedelta, timezone

from oracle import prices

WHEN = datetime(2026, 11, 25, 14, 30, tzinfo=timezone.utc)


def bar(minutes_after, close):
    return (int((WHEN + timedelta(minutes=minutes_after)).timestamp()), close)


class PriceAtTests(unittest.TestCase):
    def test_horizon_uses_last_bar_within_tolerance(self):
        # Nessuna barra a +60: l'ultima è a +56, entro la tolleranza.
        bars = [bar(0, 100.0), bar(30, 101.0), bar(56, 102.0)]
        self.assertEqual(prices.price_at(bars, WHEN + timedelta(minutes=60)), 102.0)

    def test_gap_longer_than_tolerance_is_missing(self):
        bars = [bar(0, 100.0), bar(30, 101.0)]
        self.assertIsNone(prices.price_at(bars, WHEN + timedelta(minutes=60)))

    def test_horizon_tolerance_matches_reference_price(self):
        self.assertEqual(prices.PRICE_TOLERANCE_S, 600)


if __name__ == "__main__":
    unittest.main()
