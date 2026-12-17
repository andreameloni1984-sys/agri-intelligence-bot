import unittest

from oracle import journal


def _entry(evaluation):
    return {"event_time": "2026-12-01T13:30:00+00:00",
            "published": {"delivery": "delivered", "delay_s": 0, "directions": {}, "evaluation": evaluation}}


class FontiPrezziTests(unittest.TestCase):
    def test_il_riepilogo_conta_le_valutazioni_per_fonte_prezzi(self):
        entries = [_entry({
            "Gold": {"direction": "LONG", "outcome": "CORRETTA", "fonte": "Capital.com"},
            "WTI": {"direction": "SHORT", "outcome": "ERRATA", "fonte": "Yahoo"},
        }), _entry({
            "Brent": {"direction": "LONG", "outcome": "INCERTA"},   # precedente alla registrazione della fonte
        })]
        fonti = journal._calls(entries, "published")["fonti_prezzi"]
        self.assertEqual(fonti, {"Capital.com": 1, "Yahoo": 1, "non_registrata": 1})

    def test_senza_valutazioni_il_conteggio_e_vuoto(self):
        self.assertEqual(journal._calls([], "published")["fonti_prezzi"], {})


if __name__ == "__main__":
    unittest.main()
