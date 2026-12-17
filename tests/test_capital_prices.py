import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from oracle import prices

START = datetime(2026, 12, 16, 14, 20, tzinfo=timezone.utc)
END = datetime(2026, 12, 16, 15, 35, tzinfo=timezone.utc)
CREDENTIALS = {"CAPITAL_API_KEY": "chiave-di-prova", "CAPITAL_IDENTIFIER": "utente-di-prova",
               "CAPITAL_PASSWORD": "password-di-prova"}


class Resp:
    def __init__(self, body, headers=None):
        self._body, self.headers = body, headers or {}

    def json(self):
        return self._body


def candle(minute, bid, ask):
    stamp = (START + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"snapshotTimeUTC": stamp, "closePrice": {"bid": bid, "ask": ask}}


def yahoo_body(closes):
    return {"chart": {"result": [{"timestamp": [int(START.timestamp()) + 60 * i for i in range(len(closes))],
                                  "indicators": {"quote": [{"close": closes}]}}]}}


class CapitalMinuteBarsTests(unittest.TestCase):
    def setUp(self):
        prices._capital_session.clear()

    def tearDown(self):
        prices._capital_session.clear()

    def test_without_credentials_nothing_is_requested(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(prices.net, "get", side_effect=AssertionError("nessuna richiesta")):
            self.assertEqual(prices.capital_minute_bars("GOLD", START, END), [])

    def test_window_covered_returns_mid_prices_sorted(self):
        body = {"prices": [candle(m, 3600 + m, 3602 + m) for m in range(0, 76, 1)]}
        with mock.patch.dict(os.environ, CREDENTIALS, clear=True), \
                mock.patch.object(prices, "_capital_headers", return_value={"X-CAP-API-KEY": "k"}), \
                mock.patch.object(prices.net, "get", return_value=Resp(body)) as get:
            bars = prices.capital_minute_bars("GOLD", START, END)
        self.assertEqual(bars[0], (int(START.timestamp()), 3601.0))
        self.assertEqual(len(bars), 76)
        self.assertEqual(get.call_args.kwargs["params"]["resolution"], "MINUTE")

    def test_window_not_covered_returns_empty(self):
        body = {"prices": [candle(m, 3600, 3602) for m in range(30, 40)]}   # manca l'inizio della finestra
        with mock.patch.object(prices, "_capital_headers", return_value={"X-CAP-API-KEY": "k"}), \
                mock.patch.object(prices.net, "get", return_value=Resp(body)):
            self.assertEqual(prices.capital_minute_bars("GOLD", START, END), [])


class MinuteBarsSourceTests(unittest.TestCase):
    def test_capital_is_first_for_gold_wti_brent(self):
        capital_bars = [(int(START.timestamp()), 3601.0)]
        with mock.patch.object(prices, "capital_minute_bars", return_value=capital_bars) as capital, \
                mock.patch.object(prices.net, "get", side_effect=AssertionError("Yahoo non doveva servire")):
            self.assertEqual(prices.minute_bars("GC=F", START, END), capital_bars)
        capital.assert_called_once_with("GOLD", START, END)

    def test_uncovered_window_falls_back_to_yahoo(self):
        with mock.patch.object(prices, "capital_minute_bars", return_value=[]), \
                mock.patch.object(prices.net, "get", return_value=Resp(yahoo_body([100.0, None, 101.5]))):
            bars = prices.minute_bars("CL=F", START, END)
        self.assertEqual([close for _, close in bars], [100.0, 101.5])

    def test_capital_error_falls_back_to_yahoo(self):
        with mock.patch.object(prices, "capital_minute_bars", side_effect=ValueError("login")), \
                mock.patch.object(prices.net, "get", return_value=Resp(yahoo_body([99.0]))):
            bars = prices.minute_bars("BZ=F", START, END)
        self.assertEqual([close for _, close in bars], [99.0])

    def test_symbols_without_capital_epic_never_ask_capital(self):
        with mock.patch.object(prices, "capital_minute_bars") as capital, \
                mock.patch.object(prices.net, "get", return_value=Resp(yahoo_body([5.0]))):
            prices.minute_bars("HG=F", START, END)
        capital.assert_not_called()


if __name__ == "__main__":
    unittest.main()
