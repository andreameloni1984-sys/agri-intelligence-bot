import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from oracle import weekly

ENTRY = {"event_id": "EIA:WPSR:2026-12-03", "event_time": "2026-12-03T13:30:00+00:00", "published": {
    "directions": {"Gold": "LONG", "Copper": "SHORT"}, "delivery": "delivered", "delay_s": 30,
    "evaluation": {"Gold": {"direction": "LONG", "outcome": "CORRETTA", "tp_sl": {"exit": "TP", "r": 2.0, "eur": 8.0}},
                   "Copper": {"direction": "SHORT", "outcome": "ERRATA", "tp_sl": {"exit": "SL", "r": -1.0, "eur": -4.0}},
                   "Bitcoin": {"outcome": "CORRETTA"}}}}
FRI = datetime(2026, 12, 4, 20, 30, tzinfo=timezone.utc)


class WeeklyTests(unittest.TestCase):
    def test_message(self):
        text = weekly.message([ENTRY], FRI, fetch=lambda symbol, start, end: [])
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

    def test_segnali_e_verdetto_a_un_mese(self):
        from datetime import date

        def voce(direction, phase, outcome):
            evaluation = {"Gold": {"direction": direction, "outcome": outcome, "prices": {"signal": 4000.0}}}
            item = {"directions": {"Gold": direction}, "delivery": "delivered", "delay_s": 30, "evaluation": evaluation}
            return {"event_id": "EIA:WPSR:2026-11-15", "event_time": "2026-11-15T13:30:00+00:00", phase: item}

        entries = [voce("LONG", "published", "CORRETTA"), voce("SHORT", "preliminary", "ERRATA")]
        now = datetime(2026, 12, 20, 20, 30, tzinfo=timezone.utc)
        fetch = lambda symbol, start, end: [(date(2026, 12, 15), 4100.0)]  # noqa: E731
        text = weekly.message(entries, now, fetch=fetch)
        self.assertIn("🧾 Segnali della settimana (esito a 60 minuti e giorno dopo):", text)
        self.assertIn("🧾 Segnali di un mese fa (esito a un mese):", text)
        self.assertIn("EIA WPSR 15/11 · dopo il dato · Gold LONG → ✅ giusta", text)     # verdetto a un mese, non a 60 min
        self.assertIn("EIA WPSR 15/11 · previsione · Gold SHORT → ❌ sbagliata", text)   # previsione preliminare
        self.assertIn("nessun segnale con direzione questa settimana", text)

    def test_giorno_dopo_nella_settimana(self):
        from datetime import date

        def voce(direction):
            evaluation = {"Gold": {"direction": direction, "outcome": "CORRETTA", "prices": {"signal": 4000.0}}}
            item = {"directions": {"Gold": direction}, "delivery": "delivered", "delay_s": 30, "evaluation": evaluation}
            return {"event_id": "EIA:WPSR:2026-12-18", "event_time": "2026-12-18T13:30:00+00:00", "published": item}

        now = datetime(2026, 12, 20, 20, 30, tzinfo=timezone.utc)   # domenica: lunedì 21 non ancora chiuso
        fetch = lambda symbol, start, end: [(date(2026, 12, 21), 4100.0)]  # noqa: E731
        text = weekly.message([voce("LONG")], now, fetch=fetch)
        self.assertIn("EIA WPSR 18/12 · dopo il dato · Gold LONG → ✅ giusta · giorno dopo ⏳ in corso", text)
        # lunedì già chiuso: il giorno dopo diventa un verdetto
        now = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
        text = weekly.message([voce("LONG")], now, fetch=fetch)
        self.assertIn("EIA WPSR 18/12 · dopo il dato · Gold LONG → ✅ giusta · giorno dopo ✅ giusta", text)
        text = weekly.message([voce("SHORT")], now, fetch=fetch)
        self.assertIn("Gold SHORT → ✅ giusta · giorno dopo ❌ sbagliata", text)

    def test_verdict_a_un_mese_in_corso_e_previsione_nel_riepilogo(self):
        from datetime import date
        entry = {"event_id": "DOL:CLAIMS:2026-11-25", "event_time": "2026-11-25T13:30:00+00:00",
                 "published": {"directions": {"Gold": "SHORT"}, "delivery": "delivered", "delay_s": 30,
                               "evaluation": {"Gold": {"direction": "SHORT", "outcome": "INCERTA",
                                                       "prices": {"signal": 4000.0}}}}}
        now = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)   # 25/12 festivo, primo dato utile lunedì 28
        text = weekly.message([entry], now, fetch=lambda symbol, start, end: [(date(2026, 12, 24), 4050.0)])
        self.assertIn("DOL CLAIMS 25/11 · dopo il dato · Gold SHORT → ⏳ in corso", text)
        self.assertIn("Previsione prima del dato (per scommessa): nessun segnale valutato", text)
        self.assertIn("1 in corso", text)

    def test_riepilogo_per_scommessa(self):
        def item(assets):   # assets: {asset: (direzione, esito)}
            evaluation = {a: {"direction": d, "outcome": o, "prices": {"signal": 50.0}} for a, (d, o) in assets.items()}
            return {"directions": {a: d for a, (d, _) in assets.items()}, "delivery": "delivered", "delay_s": 30,
                    "evaluation": evaluation}
        # due asset sullo stesso evento e stessa direzione: in parità, una sola scommessa incerta
        entry = {"event_id": "EIA:WPSR:2026-12-18", "event_time": "2026-12-18T13:30:00+00:00",
                 "preliminary": item({"WTI": ("SHORT", "ERRATA"), "Brent": ("SHORT", "CORRETTA")}),
                 "published": item({"Gold": ("LONG", "ERRATA")})}
        now = datetime(2026, 12, 20, 20, 30, tzinfo=timezone.utc)
        text = weekly.message([entry], now, fetch=lambda symbol, start, end: [])
        self.assertIn("Previsione prima del dato (per scommessa): 0 giuste · 0 sbagliate · 1 incerte", text)
        self.assertIn("Direzione dopo 30-60 minuti (per scommessa): 0 giuste · 1 sbagliate · 0 incerte (0% delle direzioni nette)", text)

    def test_scommessa_conta_una_volta_sola(self):
        rows = [
            {"event_id": "EIA:WPSR:2026-12-23", "phase": "preliminary", "asset": "WTI", "direction": "SHORT", "outcome": "INCERTA"},
            {"event_id": "EIA:WPSR:2026-12-23", "phase": "preliminary", "asset": "Brent", "direction": "SHORT", "outcome": "CORRETTA"},
            {"event_id": "EIA:WPSR:2026-12-23", "phase": "preliminary", "asset": "Gold", "direction": "SHORT", "outcome": "ERRATA"},
            {"event_id": "BEA:PCE:2026-11", "phase": "published", "asset": "Gold", "direction": "LONG", "outcome": "CORRETTA"},
            {"event_id": "BEA:PCE:2026-11", "phase": "published", "asset": "Bitcoin", "direction": "LONG", "outcome": "ERRATA"},
        ]
        # EIA SHORT: una giusta e una sbagliata, in parità -> incerta; BEA LONG: giusta; Bitcoin esclusa (osservazione)
        self.assertEqual(weekly._conteggio(rows, lambda r: r["outcome"]),
                         "Totale senza osservazione, per scommessa: 1 giuste · 0 sbagliate · 1 incerte · 0 senza prezzo")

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
