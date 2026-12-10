import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from oracle import ig, ig_trade, storage

NOW = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
GOLD_LEVEL = {"price": 3700.0, "stop_dist": 10.0, "target_dist": 20.0}


class FakeClient:
    def __init__(self, info=None, positions=None, confirm=None, transactions=None):
        self.info = info or {"status": "TRADEABLE", "bid": 3701.0, "offer": 3702.0,
                             "value_of_one_pip": 1.0, "margin_factor_pct": 5.0,
                             "min_deal_size": 0.1, "min_stop_distance": 1.0}
        self._positions = positions or []
        self.confirm_result = confirm or {"dealStatus": "ACCEPTED", "dealId": "DIAAAA"}
        self._transactions = transactions or []
        self.opened, self.closed = [], []

    def market(self, epic):
        return self.info

    def open_position(self, body):
        self.opened.append(body)
        return body["dealReference"]

    def confirm(self, reference):
        return self.confirm_result

    def positions(self):
        return list(self._positions)

    def close_position(self, body):
        self.closed.append(body)
        return "REF_CLOSE"

    def transactions(self, span_seconds=0):
        return list(self._transactions)


class SizingTests(unittest.TestCase):
    def test_gold_fits_the_quarter_of_the_pool(self):
        size, margin = ig_trade.plan_size(50, 3702.5, 1.0, 5, 0.1, 1.17)
        self.assertEqual(size, 0.3)
        self.assertAlmostEqual(margin, 47.5, places=1)

    def test_wti_rounds_down_to_its_step(self):
        size, margin = ig_trade.plan_size(50, 8116.0, 1.0, 10, 0.01, 1.17)
        self.assertEqual(size, 0.07)
        self.assertLessEqual(margin, 50)

    def test_brent_minimum_size_is_too_large_for_the_budget(self):
        size, margin = ig_trade.plan_size(50, 8907.8, 10.0, 10, 0.2, 1.17)
        self.assertIsNone(size)
        self.assertGreater(margin, 50)

    def test_distances_follow_the_market_factor(self):
        wti = ig_trade.MARKETS["WTI"]
        self.assertEqual(ig_trade.distances({"stop_dist": 0.8, "target_dist": 1.6}, wti), (80.0, 160.0))
        gold = ig_trade.MARKETS["Gold"]
        self.assertEqual(ig_trade.distances({"stop_dist": 10.0, "target_dist": 20.0}, gold), (10.0, 20.0))

    def test_levels_are_on_the_right_side_for_short(self):
        self.assertEqual(ig_trade.levels_in_price({"price": 100, "stop_dist": 2, "target_dist": 4}, "LONG"),
                         (98.0, 104.0))
        self.assertEqual(ig_trade.levels_in_price({"price": 100, "stop_dist": 2, "target_dist": 4}, "SHORT"),
                         (102.0, 96.0))


class PriceGuardTests(unittest.TestCase):
    def test_far_from_the_signal_is_refused(self):
        self.assertFalse(ig_trade.price_matches(3717.0, GOLD_LEVEL, ig_trade.MARKETS["Gold"]))

    def test_close_to_the_signal_is_accepted(self):
        self.assertTrue(ig_trade.price_matches(3703.0, GOLD_LEVEL, ig_trade.MARKETS["Gold"]))


class ParseTests(unittest.TestCase):
    def test_eur_amounts(self):
        self.assertEqual(ig_trade.parse_eur("EUR 12.34"), 12.34)
        self.assertEqual(ig_trade.parse_eur("-EUR 3,50"), -3.5)
        self.assertEqual(ig_trade.parse_eur("€ 4,10"), 4.1)

    def test_other_currencies_are_not_counted(self):
        self.assertIsNone(ig_trade.parse_eur("USD 5.00"))
        self.assertIsNone(ig_trade.parse_eur(None))


class OpenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch("oracle.storage.DB_PATH", os.path.join(self.tmp.name, "t.sqlite3")),
                        patch("oracle.ig_trade.eurusd", return_value=1.17),
                        patch("oracle.ig_trade._say")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_opens_a_buy_with_stop_and_target_and_saves_state(self):
        client = FakeClient()
        opened, text = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 200.0, NOW)
        self.assertTrue(opened, text)
        body = client.opened[0]
        self.assertEqual(body["direction"], "BUY")
        self.assertEqual(body["orderType"], "MARKET")
        self.assertTrue(body["forceOpen"])
        self.assertFalse(body["guaranteedStop"])
        self.assertEqual((body["stopDistance"], body["limitDistance"]), (10.0, 20.0))
        self.assertEqual(storage.load(ig_trade.STATE_KEY)["dealId"], "DIAAAA")

    def test_rejected_order_clears_state(self):
        client = FakeClient(confirm={"dealStatus": "REJECTED", "reason": "MARKET_CLOSED"})
        opened, _ = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 200.0, NOW)
        self.assertFalse(opened)
        self.assertIsNone(storage.load(ig_trade.STATE_KEY))

    def test_market_not_tradeable_is_skipped(self):
        client = FakeClient(info={"status": "EDITS_ONLY", "bid": 1, "offer": 1,
                                  "value_of_one_pip": 1, "margin_factor_pct": 5,
                                  "min_deal_size": 0.1, "min_stop_distance": 1})
        opened, text = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 200.0, NOW)
        self.assertFalse(opened)
        self.assertIn("non negoziabile", text)
        self.assertEqual(client.opened, [])

    def test_stale_price_is_skipped(self):
        client = FakeClient(info={"status": "TRADEABLE", "bid": 3600.0, "offer": 3601.0,
                                  "value_of_one_pip": 1.0, "margin_factor_pct": 5.0,
                                  "min_deal_size": 0.1, "min_stop_distance": 1.0})
        opened, text = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 200.0, NOW)
        self.assertFalse(opened)
        self.assertIn("lontano", text)

    def test_budget_below_minimum_size_is_skipped(self):
        client = FakeClient(info={"status": "TRADEABLE", "bid": 3701.0, "offer": 3702.0,
                                  "value_of_one_pip": 10.0, "margin_factor_pct": 10.0,
                                  "min_deal_size": 1.0, "min_stop_distance": 1.0})
        opened, text = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 200.0, NOW)
        self.assertFalse(opened)
        self.assertIn("taglia minima", text)


class MaintainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch("oracle.storage.DB_PATH", os.path.join(self.tmp.name, "t.sqlite3")),
                        patch("oracle.ig_trade._say")]
        for p in self.patches:
            p.start()
        storage.save(ig_trade.STATE_KEY, {
            "asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP", "direction": "BUY", "size": 0.3,
            "dealReference": "STL1", "dealId": "DIAAAA", "opened_at": NOW.isoformat()})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_closes_after_sixty_minutes_with_the_opposite_side(self):
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=61))
        self.assertEqual(client.closed, [{"dealId": "DIAAAA", "direction": "SELL",
                                          "size": 0.3, "orderType": "MARKET"}])
        self.assertIsNone(storage.load(ig_trade.STATE_KEY))

    def test_keeps_position_before_sixty_minutes(self):
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=30))
        self.assertEqual(client.closed, [])
        self.assertIsNotNone(storage.load(ig_trade.STATE_KEY))

    def test_position_gone_means_stop_or_target(self):
        client = FakeClient(positions=[])
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=30))
        self.assertIsNone(storage.load(ig_trade.STATE_KEY))
        self.assertEqual(client.closed, [])

    def test_throttled_to_five_minutes(self):
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=10))
            ig_trade.maintain(NOW + timedelta(minutes=11))
        self.assertEqual(client.closed, [])

    def test_disabled_without_config_does_nothing(self):
        with patch("oracle.ig.config", return_value=None), \
                patch("oracle.ig_trade._connect") as connect:
            ig_trade.maintain(NOW + timedelta(minutes=61))
        connect.assert_not_called()


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = patch("oracle.storage.DB_PATH", os.path.join(self.tmp.name, "t.sqlite3"))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_counts_closed_trades_once_and_ignores_cash_and_old_rows(self):
        rows = [
            {"reference": "A", "cashTransaction": False, "dateUtc": "2026-12-10T15:00:00",
             "profitAndLoss": "EUR 3.20"},
            {"reference": "B", "cashTransaction": True, "dateUtc": "2026-12-10T15:00:00",
             "profitAndLoss": "EUR 100.00"},
            {"reference": "C", "cashTransaction": False, "dateUtc": "2026-12-09T10:00:00",
             "profitAndLoss": "EUR 50.00"},
            {"reference": "D", "cashTransaction": False, "dateUtc": "2026-12-10T16:00:00",
             "profitAndLoss": "-EUR 1,20"},
        ]
        storage.save(ig_trade.LEDGER_KEY, {"started": "2026-12-10T14:00:00+00:00", "seen": [],
                                           "realized_eur": 0.0})
        client = FakeClient(transactions=rows)
        ledger = ig_trade.refresh_ledger(client, NOW)
        self.assertEqual(ledger["realized_eur"], 2.0)
        again = ig_trade.refresh_ledger(client, NOW)
        self.assertEqual(again["realized_eur"], 2.0)
        self.assertEqual(ig_trade.pool_eur(again), 202.0)


class ConfigTests(unittest.TestCase):
    def test_off_unless_explicitly_on(self):
        self.assertIsNone(ig.config({}))
        self.assertIsNone(ig.config({"IG_TRADING": "off"}))

    def test_live_is_refused(self):
        with self.assertRaises(ig.IGError):
            ig.config({"IG_TRADING": "on", "IG_ENV": "live", "IG_API_KEY": "k",
                       "IG_USERNAME": "u", "IG_PASSWORD": "p"})

    def test_missing_secret_turns_it_off(self):
        self.assertIsNone(ig.config({"IG_TRADING": "on", "IG_API_KEY": "k", "IG_USERNAME": "u"}))


if __name__ == "__main__":
    unittest.main()
