import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from oracle import weekly

ENTRY = {"event_time": "2026-12-03T13:30:00+00:00", "published": {
    "directions": {"Gold": "LONG", "Copper": "SHORT"}, "delivery": "delivered", "delay_s": 30,
    "evaluation": {"Gold": {"outcome": "CORRETTA", "tp_sl": {"exit": "TP", "r": 2.0, "eur": 8.0}},
                   "Copper": {"outcome": "ERRATA", "tp_sl": {"exit": "SL", "r": -1.0, "eur": -4.0}},
                   "Bitcoin": {"outcome": "CORRETTA"}}}}
FRI = datetime(2026, 12, 4, 20, 30, tzinfo=timezone.utc)


class WeeklyTests(unittest.TestCase):
    def test_message(self):
        text = weekly.message([ENTRY], FRI)
        self.assertIn("☭ КРАСНАЯ ЗВЕЗДА ★ — pagellino", text)
        self.assertIn("1 giuste · 1 sbagliate", text)
        self.assertIn("✅ 1 take profit · ❌ 1 stop", text)
        self.assertIn("+1,0R (+4,00 €)", text)
        self.assertIn("🪙 Bitcoin in osservazione: 1 giuste", text)
        self.assertIn("Uscite simulate: 2", text)
        self.assertNotIn("Con stop e take profit", text)

    def test_uscita_a_60_minuti_con_costo_stimato(self):
        entry = {"event_time": "2026-12-03T13:30:00+00:00", "published": {
            "directions": {"Gold": "LONG"}, "delivery": "delivered", "delay_s": 30,
            "levels": {"Gold": {"stop_dist": 10.0, "target_dist": 20.0, "price": 2000.0}},
            "evaluation": {"Gold": {"outcome": "CORRETTA",
                                    "tp_sl": {"entry": 2000.0, "exit": "60 MIN", "exit_price": 2005.0, "r": 0.5}}}}}
        text = weekly.message([entry], FRI)
        self.assertIn("⏱️ 1 chiuse a 60 min (non sono take profit)", text)
        self.assertIn("Risultato lordo: +0,5R", text)
        # costo = 0,05% di 2000 = 1,0 € sulla distanza di stop 10 -> 0,1 R; netto 0,4 R
        self.assertIn("Dopo costo stimato 0,05% a operazione (su 1 con dati completi): +0,4R", text)

    def test_senza_livelli_niente_costo(self):
        text = weekly.message([ENTRY], FRI)
        self.assertNotIn("Dopo costo stimato", text)

    def test_due_friday_evening_once(self):
        self.assertTrue(weekly.due(FRI, None)[0])
        self.assertFalse(weekly.due(FRI, weekly.due(FRI, None)[1])[0])
        self.assertFalse(weekly.due(datetime(2026, 12, 4, 15, tzinfo=timezone.utc), None)[0])

    def test_main_sends_once(self):
        from oracle import main
        with tempfile.TemporaryDirectory() as d, patch("oracle.storage.DB_PATH", os.path.join(d, "t.sqlite3")):
            sent = []
            with patch("oracle.main.send_telegram", lambda t: sent.append(t) or "delivered"):
                main._weekly_report(FRI, False)
                main._weekly_report(FRI, False)
            self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
