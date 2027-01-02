import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from oracle import ig, ig_trade, storage

NOW = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
GOLD_LEVEL = {"price": 3700.0, "stop_dist": 10.0, "target_dist": 20.0}
GOLD_INFO = {"status": "TRADEABLE", "bid": 3701.0, "offer": 3702.0, "value_of_one_pip": 1.0,
             "margin_factor_pct": 5.0, "min_deal_size": 0.1, "min_stop_distance": 1.0}


class FakeClient:
    def __init__(self, info=None, positions=None, confirm=None, transactions=None, confirm_error=False):
        self.info = info or GOLD_INFO
        self._positions = positions or []
        self.confirm_result = confirm or {"dealStatus": "ACCEPTED", "dealId": "DIAAAA"}
        self.confirm_error = confirm_error
        self._transactions = transactions or []
        self.opened, self.closed = [], []

    def market(self, epic):
        return self.info

    def open_position(self, body):
        self.opened.append(body)
        return body["dealReference"]

    def confirm(self, reference):
        if self.confirm_error:
            raise ig.IGError("conferma non ancora disponibile")
        return self.confirm_result

    def positions(self):
        return list(self._positions)

    def close_position(self, body):
        self.closed.append(body)
        return "REF_CLOSE"

    def transactions(self, span_seconds=0):
        return list(self._transactions)


class SizingTests(unittest.TestCase):
    def test_gold_fits_the_budget(self):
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

    def test_free_capital_excludes_open_margins(self):
        trades = [{"margin_eur": 47.5}, {"margin_eur": 10.0}]
        self.assertAlmostEqual(ig_trade.free_eur(200.0, trades), 142.5)


class ParseTests(unittest.TestCase):
    def test_eur_amounts(self):
        self.assertEqual(ig_trade.parse_eur("EUR 12.34"), 12.34)
        self.assertEqual(ig_trade.parse_eur("-EUR 3,50"), -3.5)
        self.assertEqual(ig_trade.parse_eur("€ 4,10"), 4.1)

    def test_other_currencies_are_not_counted(self):
        self.assertIsNone(ig_trade.parse_eur("USD 5.00"))
        self.assertIsNone(ig_trade.parse_eur(None))


class _Base(unittest.TestCase):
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


class OpenTests(_Base):
    def test_long_is_a_buy_with_stop_and_target_distances(self):
        client = FakeClient()
        opened, text, margin, state = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 50.0, NOW)
        self.assertTrue(opened, text)
        body = client.opened[0]
        self.assertEqual(body["direction"], "BUY")
        self.assertEqual(body["orderType"], "MARKET")
        self.assertTrue(body["forceOpen"])
        self.assertFalse(body["guaranteedStop"])
        self.assertEqual((body["stopDistance"], body["limitDistance"]), (10.0, 20.0))
        self.assertEqual(state["dealId"], "DIAAAA")
        self.assertEqual(state["entry_ig"], 3701.5)

    def test_short_is_a_sell(self):
        client = FakeClient()
        opened, _, _, state = ig_trade._open(client, "Gold", "SHORT", GOLD_LEVEL, 50.0, NOW)
        self.assertTrue(opened)
        self.assertEqual(client.opened[0]["direction"], "SELL")
        self.assertEqual(state["direction"], "SELL")

    def test_entry_is_the_ig_price_not_the_signal_price(self):
        far = dict(GOLD_INFO, bid=3600.0, offer=3601.0)
        client = FakeClient(info=far)
        opened, _, _, state = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 50.0, NOW)
        self.assertTrue(opened)
        self.assertEqual(state["entry_ig"], 3600.5)
        self.assertEqual(state["signal_price"], 3700.0)

    def test_rejected_order_is_not_recorded(self):
        client = FakeClient(confirm={"dealStatus": "REJECTED", "reason": "MARKET_CLOSED"})
        opened, text, margin, state = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 50.0, NOW)
        self.assertFalse(opened)
        self.assertIsNone(state)
        self.assertIn("rifiutato", text)

    def test_missing_confirmation_keeps_the_position_for_maintain(self):
        client = FakeClient(confirm_error=True)
        opened, _, _, state = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 50.0, NOW)
        self.assertTrue(opened)
        self.assertIsNone(state["dealId"])

    def test_market_not_tradeable_is_reported(self):
        client = FakeClient(info=dict(GOLD_INFO, status="EDITS_ONLY"))
        opened, text, _, _ = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 50.0, NOW)
        self.assertFalse(opened)
        self.assertIn("non negoziabile", text)
        self.assertEqual(client.opened, [])

    def test_budget_below_minimum_size_is_reported(self):
        client = FakeClient(info=dict(GOLD_INFO, value_of_one_pip=10.0, margin_factor_pct=10.0,
                                      min_deal_size=1.0))
        opened, text, _, _ = ig_trade._open(client, "Gold", "LONG", GOLD_LEVEL, 50.0, NOW)
        self.assertFalse(opened)
        self.assertIn("taglia minima", text)


class OnSignalTests(_Base):
    def test_every_signal_opens_and_the_second_uses_the_free_capital(self):
        client = FakeClient()
        levels = {"Gold": GOLD_LEVEL,
                  "WTI": {"price": 81.0, "stop_dist": 0.8, "target_dist": 1.6}}
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT1", {"Gold": "LONG", "WTI": "SHORT"}, levels, NOW)
        self.assertEqual([b["epic"] for b in client.opened], ["CS.D.CFEGOLD.CEB.IP", "CC.D.CL.UEB.IP"])
        self.assertEqual(client.opened[1]["direction"], "SELL")
        trades = storage.load(ig_trade.TRADES_KEY)
        self.assertEqual(len(trades), 2)
        # Il secondo ordine usa il 25% del capitale libero, cioè meno del primo.
        self.assertLess(trades[1]["margin_eur"], 50.0)

    def test_no_position_limit_blocks_a_new_signal(self):
        storage.save(ig_trade.TRADES_KEY, [{"asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP",
                                            "direction": "BUY", "size": 0.3, "margin_eur": 47.5,
                                            "dealId": "OLD", "opened_at": NOW.isoformat(),
                                            "dealReference": "STLOLD"}])
        client = FakeClient(positions=[{"dealId": "OLD", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT2", {"Gold": "LONG"}, {"Gold": GOLD_LEVEL}, NOW)
        self.assertEqual(len(client.opened), 1)
        self.assertEqual(len(storage.load(ig_trade.TRADES_KEY)), 2)

    def test_no_signal_means_no_order(self):
        client = FakeClient()
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT3", {"Gold": "NEUTRAL"}, {}, NOW)
        self.assertEqual(client.opened, [])

    def test_directional_signal_without_levels_is_reported_on_telegram(self):
        client = FakeClient()
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}), \
                patch("oracle.ig_trade._say") as say:
            ig_trade.on_signal("EVT5", {"Gold": "LONG", "WTI": "SHORT"}, {}, NOW)
        self.assertEqual(client.opened, [])
        say.assert_called_once()
        self.assertIn("nessun ordine", say.call_args[0][0])
        self.assertIn("Gold, WTI", say.call_args[0][0])

    def test_asset_without_levels_is_reported_and_the_others_still_trade(self):
        client = FakeClient()
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}), \
                patch("oracle.ig_trade._say") as say:
            ig_trade.on_signal("EVT6", {"Gold": "LONG", "WTI": "SHORT"}, {"Gold": GOLD_LEVEL}, NOW)
        self.assertEqual([b["epic"] for b in client.opened], ["CS.D.CFEGOLD.CEB.IP"])
        self.assertIn("WTI, prezzo non disponibile", say.call_args[0][0])

    def test_same_event_is_never_opened_twice_even_after_the_position_closed(self):
        with patch("oracle.ig_trade._connect", return_value=FakeClient()), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT4", {"Gold": "LONG"}, {"Gold": GOLD_LEVEL}, NOW)
        # La posizione viene chiusa e tolta dalla lista dei trade aperti: il segnale non deve tornare.
        storage.save(ig_trade.TRADES_KEY, [])
        client = FakeClient()
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT4", {"Gold": "LONG"}, {"Gold": GOLD_LEVEL}, NOW)
        self.assertEqual(client.opened, [])
        self.assertIn("EVT4:Gold", storage.load(ig_trade.OPENED_KEY))


class MaintainTests(_Base):
    def setUp(self):
        super().setUp()
        storage.save(ig_trade.TRADES_KEY, [{
            "asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP", "direction": "BUY", "size": 0.3,
            "margin_eur": 47.5, "dealReference": "STL1", "dealId": "DIAAAA",
            "opened_at": NOW.isoformat()}])

    def _run(self, client, minutes):
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=minutes))

    def test_closes_after_sixty_minutes_with_the_opposite_side(self):
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        self._run(client, 61)
        self.assertEqual(client.closed, [{"dealId": "DIAAAA", "direction": "SELL",
                                          "size": 0.3, "orderType": "MARKET"}])
        self.assertEqual(storage.load(ig_trade.TRADES_KEY), [])

    def test_keeps_position_before_sixty_minutes(self):
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        self._run(client, 30)
        self.assertEqual(client.closed, [])
        self.assertEqual(len(storage.load(ig_trade.TRADES_KEY)), 1)

    def test_position_gone_means_stop_or_target(self):
        client = FakeClient(positions=[])
        self._run(client, 30)
        self.assertEqual(storage.load(ig_trade.TRADES_KEY), [])
        self.assertEqual(client.closed, [])

    def test_each_trade_is_closed_by_its_own_deal_id(self):
        storage.save(ig_trade.TRADES_KEY, [
            {"asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP", "direction": "BUY", "size": 0.3,
             "margin_eur": 47.5, "dealReference": "A", "dealId": "D1", "opened_at": NOW.isoformat()},
            {"asset": "WTI", "epic": "CC.D.CL.UEB.IP", "direction": "SELL", "size": 0.07,
             "margin_eur": 48.0, "dealReference": "B", "dealId": "D2",
             "opened_at": (NOW + timedelta(minutes=20)).isoformat()}])
        client = FakeClient(positions=[{"dealId": "D1", "epic": "CS.D.CFEGOLD.CEB.IP"},
                                       {"dealId": "D2", "epic": "CC.D.CL.UEB.IP"}])
        self._run(client, 61)
        self.assertEqual([c["dealId"] for c in client.closed], ["D1"])
        self.assertEqual([t["dealId"] for t in storage.load(ig_trade.TRADES_KEY)], ["D2"])

    def test_missing_deal_id_is_recovered_from_confirmation(self):
        storage.save(ig_trade.TRADES_KEY, [{
            "asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP", "direction": "BUY", "size": 0.3,
            "margin_eur": 47.5, "dealReference": "STL9", "dealId": None,
            "opened_at": NOW.isoformat()}])
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        self._run(client, 10)
        self.assertEqual(storage.load(ig_trade.TRADES_KEY)[0]["dealId"], "DIAAAA")

    def test_throttled_to_five_minutes(self):
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        self._run(client, 10)
        self._run(client, 11)
        self.assertEqual(client.closed, [])

    def test_disabled_without_config_does_nothing(self):
        with patch("oracle.ig.config", return_value=None), \
                patch("oracle.ig_trade._connect") as connect:
            ig_trade.maintain(NOW + timedelta(minutes=61))
        connect.assert_not_called()


class LedgerTests(_Base):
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


class RegistryTests(_Base):
    """Il registro conserva ogni valutazione, ordine, chiusura e movimento del conto."""

    def _registry(self):
        return storage.load(ig_trade.REGISTRY_KEY) or []

    def test_every_decision_of_an_event_is_kept(self):
        client = FakeClient()
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT9", {"Gold": "LONG", "WTI": "NEUTRAL"},
                               {"Gold": GOLD_LEVEL, "WTI": GOLD_LEVEL}, NOW)
        reg = self._registry()
        self.assertEqual([r["tipo"] for r in reg if r["tipo"] == "evento"], ["evento"])
        ordini = [r for r in reg if r["tipo"] == "ordine"]
        self.assertEqual(len(ordini), 1)
        self.assertEqual((ordini[0]["asset"], ordini[0]["esito"]), ("Gold", "aperta"))
        self.assertEqual(ordini[0]["dealReference"], client.opened[0]["dealReference"])
        self.assertEqual((ordini[0]["bid_ig"], ordini[0]["offer_ig"]), (3701.0, 3702.0))
        self.assertIn("letto_alle", ordini[0])
        valutazioni = {r["asset"]: r["esito"] for r in reg if r["tipo"] == "valutazione"}
        self.assertEqual(valutazioni, {"WTI": "nessun segnale", "Brent": "nessun segnale",
                                       "Copper": "nessun segnale"})

    def test_skipped_order_keeps_the_reason(self):
        client = FakeClient(info=dict(GOLD_INFO, status="EDITS_ONLY"))
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.on_signal("EVT10", {"Gold": "LONG"}, {"Gold": GOLD_LEVEL}, NOW)
        ordine = [r for r in self._registry() if r["tipo"] == "ordine"][0]
        self.assertEqual(ordine["esito"], "non eseguita")
        self.assertIn("non negoziabile", ordine["motivo"])
        self.assertEqual(client.opened, [])

    def test_closure_by_stop_or_target_is_kept_with_its_entry(self):
        storage.save(ig_trade.TRADES_KEY, [{
            "asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP", "direction": "BUY", "size": 0.3,
            "margin_eur": 47.5, "dealReference": "STL1", "dealId": "DIAAAA",
            "opened_at": NOW.isoformat(), "entry_ig": 3701.5}])
        with patch("oracle.ig_trade._connect", return_value=FakeClient(positions=[])), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=30))
        chiusure = [r for r in self._registry() if r["tipo"] == "chiusura"]
        self.assertEqual(len(chiusure), 1)
        self.assertEqual((chiusure[0]["motivo"], chiusure[0]["dealId"], chiusure[0]["entry_ig"]),
                         ("stop o target", "DIAAAA", 3701.5))

    def test_sixty_minute_close_is_kept(self):
        storage.save(ig_trade.TRADES_KEY, [{
            "asset": "Gold", "epic": "CS.D.CFEGOLD.CEB.IP", "direction": "BUY", "size": 0.3,
            "margin_eur": 47.5, "dealReference": "STL1", "dealId": "DIAAAA",
            "opened_at": NOW.isoformat(), "entry_ig": 3701.5}])
        client = FakeClient(positions=[{"dealId": "DIAAAA", "epic": "CS.D.CFEGOLD.CEB.IP"}])
        with patch("oracle.ig_trade._connect", return_value=client), \
                patch("oracle.ig.config", return_value={}):
            ig_trade.maintain(NOW + timedelta(minutes=61))
        chiusure = [r for r in self._registry() if r["tipo"] == "chiusura"]
        self.assertEqual([c["motivo"] for c in chiusure], ["60 minuti"])
        self.assertEqual(len(client.closed), 1)

    def test_transactions_are_kept_once_and_cash_flows_too(self):
        rows = [
            {"reference": "A", "cashTransaction": False, "dateUtc": "2026-12-10T15:00:00",
             "profitAndLoss": "EUR 3.20", "instrumentName": "Gold"},
            {"reference": "B", "cashTransaction": True, "dateUtc": "2026-12-10T15:00:00",
             "profitAndLoss": "EUR 100.00"},
            {"reference": "C", "cashTransaction": False, "dateUtc": "2026-12-09T10:00:00",
             "profitAndLoss": "EUR 50.00"},
        ]
        storage.save(ig_trade.LEDGER_KEY, {"started": "2026-12-10T14:00:00+00:00", "seen": [],
                                           "realized_eur": 0.0})
        client = FakeClient(transactions=rows)
        ig_trade.refresh_ledger(client, NOW)
        ig_trade.refresh_ledger(client, NOW)
        reg = self._registry()
        self.assertEqual([r["tipo"] for r in reg], ["transazione", "movimento_conto"])
        self.assertEqual(reg[0]["riga"]["reference"], "A")
        self.assertEqual(reg[0]["riga"]["instrumentName"], "Gold")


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
