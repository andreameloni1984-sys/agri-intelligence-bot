"""Osservazione BCE: titoli, esito dalla serie FRED e flusso di preavviso ed esito.

Le righe ForexFactory qui sono SINTETICHE: la settimana attuale non ha decisioni BCE, quindi
il titolo reale non è verificabile da questo ambiente. I valori della serie (2,65% fino al
16 giugno 2026, 2,40% dal 17) sono quelli della serie FRED ECBMRRFR.
"""
from datetime import date, datetime, timedelta, timezone
import os
import tempfile
import unittest
from unittest.mock import patch

from oracle import ecb, main, storage

RATE_ROW = {"title": "Main Refinancing Rate", "country": "EUR", "date": "2026-06-11T14:15:00+02:00",
            "impact": "High", "forecast": "", "previous": "2.65%"}
DECISION_UTC = datetime(2026, 6, 11, 12, 15, tzinfo=timezone.utc)
DAY = date(2026, 6, 11)


def series(last, after=2.40):
    """Serie giornaliera: 2,65% fino al 16 giugno, poi `after` dal 17 (data di efficacia)."""
    days = [date(2026, 6, 8) + timedelta(days=i) for i in range((last - date(2026, 6, 8)).days + 1)]
    return [(day, 2.65 if day < date(2026, 6, 17) else after) for day in days]


def at(hour, minute=0, day=11):
    return datetime(2026, 6, day, hour, minute, tzinfo=timezone.utc)


class RulesTest(unittest.TestCase):
    def test_only_rate_decisions_are_kept(self):
        self.assertTrue(ecb.is_ecb_rate(RATE_ROW))
        for title in ("ECB President Lagarde Speaks", "ECB Monetary Policy Statement", "Unemployment Rate"):
            self.assertFalse(ecb.is_ecb_rate({**RATE_ROW, "title": title}), title)
        self.assertFalse(ecb.is_ecb_rate({**RATE_ROW, "country": "USD", "title": "Federal Funds Rate"}))

    def test_decisions_are_utc_and_not_duplicated(self):
        twin = {**RATE_ROW, "title": "ECB Interest Rate Decision"}
        items = ecb.decisions([RATE_ROW, twin])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["stamp"], DECISION_UTC.isoformat())
        self.assertEqual(items[0]["id"], "ecb:20260611T1215")

    def test_outcome_waits_for_the_effective_date(self):
        self.assertIsNone(ecb.outcome(series(date(2026, 6, 16)), DAY))
        self.assertEqual(ecb.outcome(series(date(2026, 6, 18)), DAY),
                         {"previous": 2.65, "current": 2.40, "change_bp": -25})

    def test_hold_is_reported_as_unchanged(self):
        self.assertEqual(ecb.outcome(series(date(2026, 6, 18), after=2.65), DAY)["change_bp"], 0)

    def test_texts_state_no_direction(self):
        item = ecb.decisions([RATE_ROW])[0]
        texts = [ecb.preliminary_text(item, series(date(2026, 6, 10))),
                 ecb.published_text(item, {"previous": 2.65, "current": 2.40, "change_bp": -25}),
                 ecb.late_text(item)]
        for text in texts:
            self.assertIn("nessun segnale", text.lower())
            for word in ("LONG", "SHORT", "COMPRA", "VENDI", "APERTURA", "chiudi"):
                self.assertNotIn(word, text)
        self.assertIn("taglio di 25 punti base", texts[1])
        self.assertIn("2,65%", texts[0])


class FlowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch("oracle.storage.DB_PATH", os.path.join(directory.name, "t.sqlite3")))
        self.feed = {"series": series(date(2026, 6, 10))}
        self.enterContext(patch("oracle.ecb.fetch_series", side_effect=lambda: self.feed["series"]))
        self.enterContext(patch("oracle.main.forexfactory_week", return_value=[RATE_ROW]))
        self.sent = []
        self.enterContext(patch("oracle.main.send_telegram",
                                side_effect=lambda text: self.sent.append(text) or "delivered"))

    def run_at(self, when, values=None):
        if values is not None:
            self.feed["series"] = values
        return main._ecb_observation(when, dry_run=False)

    def test_preliminary_then_outcome_once(self):
        self.assertEqual(self.run_at(at(11, 0)), DECISION_UTC - timedelta(minutes=30))
        self.assertEqual(self.sent, [])
        self.run_at(at(11, 50))
        self.run_at(at(11, 55))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("nessun segnale", self.sent[0].lower())
        self.run_at(at(9, 0, day=17), series(date(2026, 6, 16)))   # efficacia non ancora nella serie
        self.assertEqual(len(self.sent), 1)
        self.run_at(at(9, 0, day=18), series(date(2026, 6, 18)))   # efficacia nella serie: esito
        self.assertEqual(len(self.sent), 2)
        self.assertIn("taglio di 25 punti base", self.sent[1])
        self.run_at(at(15, 0, day=18), series(date(2026, 6, 18)))  # già inviato: nessun doppione
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(storage.load("ecb_pending"), {})

    def test_late_notice_when_fred_never_reaches_the_effective_date(self):
        self.run_at(at(11, 50), series(date(2026, 6, 10)))
        self.run_at(at(12, 30, day=21), series(date(2026, 6, 16)))  # dieci giorni dopo la decisione
        self.assertEqual(len(self.sent), 2)
        self.assertIn("non letto", self.sent[-1])
        self.assertEqual(storage.load("ecb_pending"), {})


if __name__ == "__main__":
    unittest.main()
