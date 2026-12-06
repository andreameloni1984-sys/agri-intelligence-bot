"""Anteprima dell'inflazione flash dell'area euro: solo consenso e precedente, nessun segnale.

Le due righe ForexFactory sono copiate dal feed della settimana del 1 dicembre 2026
(titolo, data, consenso e precedente reali). Non c'è ancora nessun esito: la fonte
ufficiale non è verificabile da questo ambiente.
"""
from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest
from unittest.mock import patch

from oracle import eurozone, main, storage

HEADLINE = {"title": "CPI Flash Estimate y/y", "country": "EUR", "date": "2026-12-01T05:00:00-05:00",
            "impact": "High", "forecast": "3.8%", "previous": "4.0%"}
CORE = {"title": "Core CPI Flash Estimate y/y", "country": "EUR", "date": "2026-12-01T05:00:00-05:00",
        "impact": "High", "forecast": "2.6%", "previous": "2.5%"}
UNEMPLOYMENT = {**HEADLINE, "title": "Unemployment Rate"}
STAMP = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def at(hour, minute=0):
    return datetime(2026, 12, 1, hour, minute, tzinfo=timezone.utc)


class RulesTest(unittest.TestCase):
    def test_only_flash_inflation_rows_are_kept(self):
        self.assertTrue(eurozone.is_flash(HEADLINE))
        self.assertTrue(eurozone.is_flash(CORE))
        self.assertFalse(eurozone.is_flash(UNEMPLOYMENT))
        self.assertFalse(eurozone.is_flash({**HEADLINE, "country": "USD"}))

    def test_previews_are_utc_and_one_per_series(self):
        items = eurozone.previews([HEADLINE, CORE, HEADLINE])
        self.assertEqual(len(items), 2)
        self.assertEqual({item["stamp"] for item in items}, {STAMP.isoformat()})
        self.assertEqual({item["title"] for item in items},
                         {"Inflazione area euro (flash)", "Inflazione core area euro (flash)"})

    def test_preview_shows_values_and_no_direction(self):
        text = eurozone.preview_text(eurozone.previews([HEADLINE])[0])
        self.assertIn("Consenso: 3,8%", text)
        self.assertIn("Precedente: 4,0%", text)
        self.assertIn("nessun segnale", text.lower())
        for word in ("LONG", "SHORT", "COMPRA", "VENDI", "APERTURA", "chiudi"):
            self.assertNotIn(word, text)


class FlowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch("oracle.storage.DB_PATH", os.path.join(directory.name, "t.sqlite3")))
        self.enterContext(patch("oracle.main.forexfactory_week", return_value=[HEADLINE, CORE, UNEMPLOYMENT]))
        self.sent = []
        self.enterContext(patch("oracle.main.send_telegram",
                                side_effect=lambda text: self.sent.append(text) or "delivered"))

    def test_one_preview_per_series_before_release_then_nothing(self):
        self.assertEqual(main._eurozone_preview(at(9, 0), dry_run=False), STAMP - timedelta(minutes=30))
        self.assertEqual(self.sent, [])
        main._eurozone_preview(at(9, 45), dry_run=False)
        main._eurozone_preview(at(9, 50), dry_run=False)
        self.assertEqual(len(self.sent), 2)
        main._eurozone_preview(at(10, 5), dry_run=False)   # dopo l'uscita: nessun esito, nessun doppione
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(storage.load("eu_pending"), {})


if __name__ == "__main__":
    unittest.main()
