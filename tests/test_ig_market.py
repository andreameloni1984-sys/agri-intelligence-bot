import unittest
from unittest import mock

from oracle import ig, ig_trade

# Formato reale di GET /markets/{epic}: IG restituisce molti numeri come stringhe.
RISPOSTA_ORO = {
    "snapshot": {"marketStatus": "TRADEABLE", "bid": "3701.0", "offer": "3702.0", "updateTimeUTC": "13:30:00"},
    "instrument": {"valueOfOnePip": "1", "marginFactor": "5", "marginFactorUnit": "PERCENTAGE"},
    "dealingRules": {"minDealSize": {"value": "0.01"}, "minNormalStopOrLimitDistance": {"value": "1.0"}},
}


class NumeroTests(unittest.TestCase):
    def test_stringhe_numeriche_diventano_float(self):
        self.assertEqual(ig.numero("1"), 1.0)
        self.assertEqual(ig.numero("5.0"), 5.0)
        self.assertEqual(ig.numero(2), 2.0)

    def test_valori_non_numerici_diventano_none(self):
        self.assertIsNone(ig.numero(None))
        self.assertIsNone(ig.numero(""))
        self.assertIsNone(ig.numero("n/d"))
        self.assertIsNone(ig.numero(True))


class MarketParserTests(unittest.TestCase):
    def _client(self):
        return ig.IGClient({"base": "https://demo-api.ig.com/gateway/deal", "api_key": "k",
                            "username": "u", "password": "p"}, http=mock.Mock())

    def test_il_parser_restituisce_numeri_anche_se_ig_manda_stringhe(self):
        client = self._client()
        with mock.patch.object(client, "get", return_value=RISPOSTA_ORO):
            info = client.market("CS.D.CFEGOLD.CEB.IP")
        self.assertEqual(info["bid"], 3701.0)
        self.assertEqual(info["offer"], 3702.0)
        self.assertEqual(info["value_of_one_pip"], 1.0)
        self.assertEqual(info["margin_factor_pct"], 5.0)
        self.assertEqual(info["min_deal_size"], 0.01)
        self.assertEqual(info["min_stop_distance"], 1.0)

    def test_il_dimensionamento_non_solleva_piu_typeerror(self):
        client = self._client()
        with mock.patch.object(client, "get", return_value=RISPOSTA_ORO):
            info = client.market("CS.D.CFEGOLD.CEB.IP")
        mid = (info["bid"] + info["offer"]) / 2
        size, margin = ig_trade.plan_size(50.0, mid, info["value_of_one_pip"], info["margin_factor_pct"],
                                          info["min_deal_size"], 1.07)
        self.assertIsNotNone(size)
        self.assertGreater(margin, 0)


if __name__ == "__main__":
    unittest.main()
