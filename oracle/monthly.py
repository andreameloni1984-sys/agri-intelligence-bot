"""Riepilogo mensile del diario di Stella Rossa su Telegram: `python -m oracle.monthly`.

Il workflow stella-mensile.yml lo esegue il primo giorno del mese e manda le cifre del
mese precedente, con quelle cumulate dall'inizio del diario. Legge soltanto il diario
ripristinato dalla cache: non scrive nulla e non tocca le previsioni.
"""
from __future__ import annotations

import logging
import math
import os
from datetime import datetime, timedelta, timezone

from . import journal, storage
from .notify import send_telegram

MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
        "agosto", "settembre", "ottobre", "novembre", "dicembre"]


def previous_month(today: datetime) -> tuple[int, int]:
    """Anno e mese precedenti a quello di `today`."""
    first = today.replace(day=1)
    last_of_previous = first - timedelta(days=1)
    return last_of_previous.year, last_of_previous.month


def month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """Inizio (incluso) e fine (esclusa) del mese in UTC."""
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def entries_in(entries: list[dict], start: datetime, end: datetime) -> list[dict]:
    """Eventi del diario il cui orario cade nell'intervallo [start, end)."""
    return [entry for entry in entries
            if start <= datetime.fromisoformat(entry["event_time"]) < end]


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Intervallo di confidenza al 95% per una percentuale (metodo di Wilson)."""
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _it(value: float, digits: int = 2) -> str:
    """Numero in formato italiano: virgola come separatore decimale, segno esplicito."""
    return f"{value:+.{digits}f}".replace(".", ",")


def _direction_line(dopo_dato: dict) -> str:
    """Le voci contano chiamate (un asset per volta), non eventi: un evento può avere più asset."""
    correct, wrong = dopo_dato["corrette"], dopo_dato["errate"]
    n = correct + wrong
    head = f"Chiamate dopo il dato (una per asset): {dopo_dato['valutate']}, di cui con esito {n}."
    if n == 0:
        return (f"{head} Nessuna con esito "
                f"(incerte {dopo_dato['incerte']}, senza prezzi {dopo_dato['prezzi_mancanti']}).")
    low, high = wilson(correct, n)
    return (f"{head} Corrette {correct} su {n} ({100 * correct / n:.0f}%, "
            f"intervallo 95%: {100 * low:.0f}–{100 * high:.0f}%). "
            f"Errate {wrong}, incerte {dopo_dato['incerte']}, senza prezzi {dopo_dato['prezzi_mancanti']}.")


def _stops_line(calls: dict) -> str:
    trades = calls["con_stop_e_take_profit"]
    if trades["operazioni"] == 0:
        return "Operazioni con stop e take profit: nessuna."
    return (f"Operazioni con stop e take profit: {trades['operazioni']} "
            f"(TP {trades['take_profit']}, SL {trades['stop_loss']}, "
            f"chiuse a 60 minuti {trades['chiuse_a_60_minuti']}), "
            f"risultato {_it(trades['risultato_totale_R'])} R.")


def _preview_line(calls: dict) -> str:
    correct, wrong = calls["corrette"], calls["errate"]
    n = correct + wrong
    if n == 0:
        return "Previsione preliminare: nessuna chiamata con esito."
    return (f"Previsione preliminare: {correct} corrette su {n} chiamate con esito, "
            f"risultato {_it(calls['con_stop_e_take_profit']['risultato_totale_R'])} R.")


def format_report(label: str, stats: dict) -> str:
    """Testo del messaggio per un periodo, a partire dalle statistiche di `journal.stats`."""
    coverage = stats["copertura_dato_pubblicato_pct"]
    coverage_text = "n.d." if coverage is None else f"{coverage:.0f}%".replace(".", ",")
    return "\n".join([
        f"📊 Stella Rossa, {label}",
        f"Eventi conclusi: {stats['eventi_conclusi']} (dato pubblicato: {coverage_text}).",
        _direction_line(stats["dopo_dato"]),
        _stops_line(stats["dopo_dato"]),
        _preview_line(stats["previsione_preliminare"]),
        "Campione piccolo: non è ancora una conclusione. Le cifre vanno lette insieme all'intervallo.",
        "Le chiamate dello stesso evento non sono indipendenti: contano come una sola osservazione per evento.",
    ])


def build_messages(entries: list[dict], year: int, month: int, now: datetime) -> list[str]:
    """Due messaggi: il mese indicato e il diario completo dall'inizio."""
    start, end = month_bounds(year, month)
    monthly = journal.stats(entries_in(entries, start, end), now=now)
    cumulative = journal.stats(entries, now=now)
    return [
        format_report(f"{MESI[month - 1]} {year}", monthly),
        format_report("dall'inizio del diario", cumulative),
    ]


def main(now: datetime | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    now = now or datetime.now(timezone.utc)
    override = os.getenv("MONTHLY_MONTH", "").strip()   # AAAA-MM, solo per esecuzioni manuali
    if override:
        year, month = (int(part) for part in override.split("-"))
    else:
        year, month = previous_month(now)
    entries = storage.journal_entries()
    for text in build_messages(entries, year, month, now):
        status = send_telegram(text)
        logging.info("[MENSILE] invio: %s", status)
        if status not in {"delivered", "dry_run"}:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
