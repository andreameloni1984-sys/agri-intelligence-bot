import unittest
from datetime import datetime, timezone

from oracle import monthly


def entry(event_time, **phases):
    return {"event_id": event_time, "event_time": event_time, **phases}


def published(directions, evaluation=None, tp_sl=None):
    phase = {"directions": directions, "evaluation": evaluation or {}}
    if tp_sl:
        phase["evaluation"] = {"Oro": {"outcome": "CORRETTA", "tp_sl": tp_sl}}
    return phase


class PreviousMonthTests(unittest.TestCase):
    def test_january_points_to_december_of_previous_year(self):
        self.assertEqual(monthly.previous_month(datetime(2027, 1, 1, 8, tzinfo=timezone.utc)), (2026, 12))

    def test_mid_year(self):
        self.assertEqual(monthly.previous_month(datetime(2026, 6, 1, tzinfo=timezone.utc)), (2026, 5))

    def test_month_bounds_december_ends_in_january(self):
        start, end = monthly.month_bounds(2026, 12)
        self.assertEqual(start, datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(end, datetime(2027, 1, 1, tzinfo=timezone.utc))


class EntriesInTests(unittest.TestCase):
    def test_keeps_only_events_inside_the_month(self):
        entries = [entry("2026-11-30T13:30:00+00:00"), entry("2026-12-09T13:30:00+00:00"),
                   entry("2027-01-02T13:30:00+00:00")]
        start, end = monthly.month_bounds(2026, 12)
        kept = monthly.entries_in(entries, start, end)
        self.assertEqual([e["event_time"] for e in kept], ["2026-12-09T13:30:00+00:00"])


class WilsonTests(unittest.TestCase):
    def test_three_of_four_interval(self):
        low, high = monthly.wilson(3, 4)
        self.assertAlmostEqual(low, 0.30, delta=0.01)
        self.assertAlmostEqual(high, 0.95, delta=0.01)

    def test_interval_contains_fifty_percent_for_small_sample(self):
        low, high = monthly.wilson(3, 4)
        self.assertLess(low, 0.5)
        self.assertGreater(high, 0.5)

    def test_no_sample_gives_none(self):
        self.assertIsNone(monthly.wilson(0, 0))


class FormatTests(unittest.TestCase):
    def test_report_states_counts_and_small_sample_warning(self):
        stats = {
            "eventi_conclusi": 2,
            "copertura_dato_pubblicato_pct": 100.0,
            "dopo_dato": {"con_stop_e_take_profit": {"operazioni": 1, "take_profit": 0, "stop_loss": 0,
                                                     "chiuse_a_60_minuti": 1, "risultato_totale_R": 0.5,
                                                     "risultato_totale_eur": 2.0},
                          "valutate": 2, "corrette": 1, "errate": 1, "incerte": 0,
                          "prezzi_mancanti": 0, "direzioni_corrette_pct": 50.0},
            "previsione_preliminare": {"con_stop_e_take_profit": {"operazioni": 0, "take_profit": 0,
                                                                 "stop_loss": 0, "chiuse_a_60_minuti": 0,
                                                                 "risultato_totale_R": 0,
                                                                 "risultato_totale_eur": 0},
                                       "valutate": 0, "corrette": 0, "errate": 0, "incerte": 0,
                                       "prezzi_mancanti": 0, "direzioni_corrette_pct": None},
        }
        text = monthly.format_report("dicembre 2026", stats)
        self.assertIn("Stella Rossa, dicembre 2026", text)
        self.assertIn("Eventi conclusi: 2 (dato pubblicato: 100%).", text)
        self.assertIn("Corrette 1 su 2 (50%", text)
        self.assertIn("Chiamate dopo il dato (una per asset): 2, di cui con esito 2.", text)
        self.assertIn("+0,50 R", text)
        self.assertIn("Previsione preliminare: nessuna chiamata con esito.", text)
        self.assertIn("Campione piccolo", text)

    def test_empty_month_has_no_division_errors(self):
        empty_stats = {
            "eventi_conclusi": 0, "copertura_dato_pubblicato_pct": None,
            "dopo_dato": {"con_stop_e_take_profit": {"operazioni": 0, "take_profit": 0, "stop_loss": 0,
                                                     "chiuse_a_60_minuti": 0, "risultato_totale_R": 0,
                                                     "risultato_totale_eur": 0},
                          "valutate": 0, "corrette": 0, "errate": 0, "incerte": 0,
                          "prezzi_mancanti": 0, "direzioni_corrette_pct": None},
            "previsione_preliminare": {"con_stop_e_take_profit": {"operazioni": 0, "take_profit": 0,
                                                                 "stop_loss": 0, "chiuse_a_60_minuti": 0,
                                                                 "risultato_totale_R": 0,
                                                                 "risultato_totale_eur": 0},
                                       "valutate": 0, "corrette": 0, "errate": 0, "incerte": 0,
                                       "prezzi_mancanti": 0, "direzioni_corrette_pct": None},
        }
        text = monthly.format_report("novembre 2026", empty_stats)
        self.assertIn("dato pubblicato: n.d.", text)
        self.assertIn("Nessuna con esito", text)
        self.assertIn("Operazioni con stop e take profit: nessuna.", text)


class BuildMessagesTests(unittest.TestCase):
    def test_monthly_message_counts_only_that_month(self):
        entries = [
            entry("2026-11-05T13:30:00+00:00", published={"directions": {"Oro": "LONG"}, "delivery": "delivered",
                                                           "delay_s": 5, "evaluation": {}}),
            entry("2026-12-09T13:30:00+00:00", published={"directions": {"Oro": "SHORT"}, "delivery": "delivered",
                                                           "delay_s": 7, "evaluation": {}}),
        ]
        now = datetime(2027, 1, 2, tzinfo=timezone.utc)
        messages = monthly.build_messages(entries, 2026, 12, now)
        self.assertEqual(len(messages), 2)
        self.assertIn("Stella Rossa, dicembre 2026", messages[0])
        self.assertIn("Eventi conclusi: 1 ", messages[0])
        self.assertIn("Eventi conclusi: 2 ", messages[1])


if __name__ == "__main__":
    unittest.main()
