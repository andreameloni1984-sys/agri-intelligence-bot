import unittest
from datetime import date, datetime, timedelta, timezone

from oracle import horizon

NOW = datetime(2026, 12, 20, 20, 30, tzinfo=timezone.utc)
QUANDO = datetime(2026, 11, 15, 13, 30, tzinfo=timezone.utc)     # 35 giorni prima di NOW
A_UN_MESE = date(2026, 12, 15)                                     # QUANDO + 30 giorni


def voce(event_id, direction, signal_price, outcome="CORRETTA", phase="published", when=QUANDO):
    evaluation = {"Gold": {"direction": direction, "outcome": outcome, "prices": {"signal": signal_price}}}
    item = {"directions": {"Gold": direction}, "delivery": "delivered", "delay_s": 30, "evaluation": evaluation}
    return {"event_id": event_id, "event_time": when.isoformat(), phase: item}


def finto(chiusure):
    def fetch(symbol, start, end):
        return [(day, prezzo) for day, prezzo in chiusure if start.date() <= day <= end.date()]
    return fetch


class HorizonTests(unittest.TestCase):
    def test_verdict_dalla_parte_giusta_e_sbagliata(self):
        closes = [(A_UN_MESE, 4100.0)]
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, closes)["outcome"], "CORRETTA")
        self.assertEqual(horizon.verdict("SHORT", 4000.0, QUANDO, closes)["outcome"], "ERRATA")

    def test_verdict_senza_prezzo_o_con_dato_troppo_tardi(self):
        self.assertEqual(horizon.verdict("LONG", None, QUANDO, [(A_UN_MESE, 4100.0)])["outcome"],
                         horizon.SENZA_PREZZO)
        tardi = [(A_UN_MESE + timedelta(days=horizon.TOLERANCE_DAYS + 1), 4100.0)]
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, tardi)["outcome"], horizon.SENZA_PREZZO)

    def test_verdict_in_corso_finche_il_dato_non_esce(self):
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, [], date(2026, 12, 15))["outcome"], "IN CORSO")
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, [], date(2026, 12, 20))["outcome"], "IN CORSO")
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, [], date(2026, 12, 21))["outcome"],
                         horizon.SENZA_PREZZO)
        # la barra del giorno target è ancora aperta
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, [(A_UN_MESE, 4100.0)], A_UN_MESE)["outcome"],
                         "IN CORSO")
        # senza `today` il comportamento resta quello di prima
        self.assertEqual(horizon.verdict("LONG", 4000.0, QUANDO, [])["outcome"], horizon.SENZA_PREZZO)

    def test_one_month_rows_prende_solo_i_segnali_maturi(self):
        entries = [voce("EIA:WPSR:2026-11-15", "LONG", 4000.0),
                   voce("EIA:WPSR:2026-12-18", "LONG", 4000.0, when=datetime(2026, 12, 18, 13, 30, tzinfo=timezone.utc))]
        rows = horizon.one_month_rows(entries, NOW, fetch=finto([(A_UN_MESE, 4100.0)]))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mese"]["outcome"], "CORRETTA")
        self.assertEqual(rows[0]["mese"]["giorno"], "2026-12-15")

    def test_signal_rows_include_previsioni_e_dati(self):
        entries = [voce("DOL:CLAIMS:2026-11-15", "SHORT", 4000.0, phase="preliminary"),
                   voce("DOL:CLAIMS:2026-11-15", "SHORT", 4000.0, phase="published")]
        fasi = [r["phase"] for r in horizon.signal_rows(entries)]
        self.assertEqual(sorted(fasi), ["preliminary", "published"])

    def test_giorno_dopo_solo_se_gia_chiuso(self):
        # segnale venerdì 18/12, giorno dopo lunedì 21/12
        signal_at = datetime(2026, 12, 18, 13, 30, tzinfo=timezone.utc)
        lunedi = [(date(2026, 12, 21), 4100.0)]
        self.assertEqual(horizon.next_day_verdict("LONG", 4000.0, signal_at, lunedi, date(2026, 12, 22))["outcome"],
                         "CORRETTA")
        self.assertEqual(horizon.next_day_verdict("SHORT", 4000.0, signal_at, lunedi, date(2026, 12, 22))["outcome"],
                         "ERRATA")
        # lunedì ancora in corso: la barra del 21 non è chiusa
        self.assertEqual(horizon.next_day_verdict("LONG", 4000.0, signal_at, lunedi, date(2026, 12, 21))["outcome"],
                         "IN CORSO")
        # domenica 20/12, lunedì non ancora arrivato e nessun dato: ancora in corso, non "senza prezzo"
        self.assertEqual(horizon.next_day_verdict("LONG", 4000.0, signal_at, [], date(2026, 12, 20))["outcome"],
                         "IN CORSO")
        # lunedì passato e nessun dato: senza prezzo
        self.assertEqual(horizon.next_day_verdict("LONG", 4000.0, signal_at, [], date(2026, 12, 22))["outcome"],
                         horizon.SENZA_PREZZO)

    def test_event_label(self):
        self.assertEqual(horizon.event_label("EIA:WPSR:2026-12-16", datetime(2026, 12, 16, tzinfo=timezone.utc)),
                         "EIA WPSR 16/12")


if __name__ == "__main__":
    unittest.main()
