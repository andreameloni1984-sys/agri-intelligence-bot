"""Esito di ogni segnale: a 60 minuti (dal diario) e a un mese (chiusura giornaliera).

Il diario misura solo la prima ora. Qui si guarda cosa è successo dopo un mese, con la
chiusura giornaliera del primo giorno utile da quella data. Un segnale matura dopo 30 giorni,
quindi il pagellino lo verifica una sola volta, quando è maturo.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from . import net
from .analysis import OBSERVED
from .prices import CHART_URL, SYMBOLS

HORIZON_DAYS = 30
TOLERANCE_DAYS = 5        # se il primo giorno utile è più di così in ritardo, il prezzo manca
SENZA_PREZZO = "SENZA PREZZO"


def daily_closes(symbol, start, end):
    """Chiusure giornaliere (data, prezzo) tra start ed end, da Yahoo."""
    chart = net.get(CHART_URL.format(symbol=symbol), timeout=10, params={
        "interval": "1d", "period1": int(start.timestamp()), "period2": int(end.timestamp())}).json()["chart"]
    result = chart["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    return [(datetime.fromtimestamp(int(stamp), tz=timezone.utc).date(), float(close))
            for stamp, close in zip(result.get("timestamp") or [], closes)
            if close is not None and close > 0]


def verdict(direction, reference, signal_at, closes, today=None):
    """La chiusura del primo giorno utile dopo 30 giorni è dalla parte indicata rispetto a `reference`?

    Con `today` si distingue "il dato non è ancora uscito" (in corso) da "il dato manca" (senza prezzo)."""
    target = (signal_at + timedelta(days=HORIZON_DAYS)).date()
    later = sorted((day, close) for day, close in closes if day >= target)
    if reference is None:
        return {"outcome": SENZA_PREZZO}
    if not later:
        ancora_nella_tolleranza = today is not None and today <= target + timedelta(days=TOLERANCE_DAYS)
        return {"outcome": "IN CORSO" if ancora_nella_tolleranza else SENZA_PREZZO}
    day, close = later[0]
    if (day - target).days > TOLERANCE_DAYS:
        return {"outcome": SENZA_PREZZO}
    if today is not None and day >= today:   # la barra di oggi non è ancora chiusa
        return {"outcome": "IN CORSO"}
    move = (close - reference) * (1 if direction == "LONG" else -1)
    outcome = "CORRETTA" if move > 0 else "ERRATA" if move < 0 else "INCERTA"
    return {"outcome": outcome, "prezzo": close, "giorno": day.isoformat()}


def signal_rows(entries):
    """Una riga per asset con direzione, per fase: previsione preliminare e dato pubblicato."""
    rows = []
    for entry in entries:
        when = datetime.fromisoformat(entry["event_time"])
        for phase in ("preliminary", "published"):
            evaluation = (entry.get(phase) or {}).get("evaluation") or {}
            for asset, row in evaluation.items():
                if not isinstance(row, dict) or row.get("direction") not in {"LONG", "SHORT"}:
                    continue
                rows.append({"event_id": entry["event_id"], "when": when, "phase": phase, "asset": asset,
                             "direction": row["direction"], "outcome": row.get("outcome"),
                             "reference": (row.get("prices") or {}).get("signal"),
                             "tp_sl": row.get("tp_sl")})
    return rows


def event_label(event_id, when):
    """'EIA:WPSR:2026-12-16' -> 'EIA WPSR 16/12'."""
    parts = event_id.split(":")
    name = " ".join(parts[:-1]) if len(parts) > 1 else event_id
    return f"{name} {when:%d/%m}"


def _next_weekday(day):
    following = day + timedelta(days=1)
    while following.weekday() >= 5:   # sabato e domenica non hanno chiusura
        following += timedelta(days=1)
    return following


def next_day_verdict(direction, reference, signal_at, closes, today):
    """Chiusura del giorno di borsa successivo al segnale, solo se è già conclusa (prima di oggi)."""
    if reference is None:
        return {"outcome": SENZA_PREZZO}
    following = sorted((day, close) for day, close in closes if day > signal_at.date())
    if not following:
        # il giorno dopo non è ancora arrivato, oppure il dato non c'è ancora
        return {"outcome": "IN CORSO" if _next_weekday(signal_at.date()) >= today else SENZA_PREZZO}
    day, close = following[0]
    if day >= today:   # la barra di oggi non è ancora chiusa
        return {"outcome": "IN CORSO"}
    move = (close - reference) * (1 if direction == "LONG" else -1)
    outcome = "CORRETTA" if move > 0 else "ERRATA" if move < 0 else "INCERTA"
    return {"outcome": outcome, "prezzo": close, "giorno": day.isoformat()}


def _closes_for(rows, fetch, back_days, forward_days):
    """Chiusure giornaliere per ogni asset dei segnali; un errore lascia la lista vuota."""
    closes_by_asset = {}
    for asset in {row["asset"] for row in rows}:
        closes = []
        symbol = SYMBOLS.get(asset)
        if symbol:
            whens = [row["when"] for row in rows if row["asset"] == asset]
            try:
                closes = fetch(symbol, min(whens) - timedelta(days=back_days),
                               max(whens) + timedelta(days=forward_days))
            except Exception as exc:   # un dato mancante non deve bloccare il pagellino
                logging.warning("[HORIZON] asset=%s error=%s", asset, type(exc).__name__)
        closes_by_asset[asset] = closes
    return closes_by_asset


def _reference(row, closes):
    """Prezzo del segnale; senza il prezzo a 1 minuto si usa la chiusura del giorno del segnale."""
    if row["reference"] is not None:
        return row["reference"]
    same_day = [close for day, close in closes if day == row["when"].date()]
    return same_day[0] if same_day else None


def one_month_rows(entries, now, fetch=daily_closes, window_days=7):
    """Segnali di 30–37 giorni fa, ognuno con l'esito a un mese."""
    latest = now - timedelta(days=HORIZON_DAYS)
    earliest = latest - timedelta(days=window_days)
    due = [row for row in signal_rows(entries) if earliest <= row["when"] <= latest]
    closes_by_asset = _closes_for(due, fetch, 2, HORIZON_DAYS + TOLERANCE_DAYS + 2)
    return [{**row, "mese": verdict(row["direction"], _reference(row, closes_by_asset.get(row["asset"], [])),
                                    row["when"], closes_by_asset.get(row["asset"], []), now.date())}
            for row in due]


def week_rows(entries, now, fetch=daily_closes):
    """Segnali degli ultimi 7 giorni, con l'esito del giorno dopo quando è già disponibile."""
    rows = [row for row in signal_rows(entries) if now - row["when"] <= timedelta(days=7)]
    closes_by_asset = _closes_for(rows, fetch, 2, 3)
    out = []
    for row in rows:
        closes = closes_by_asset.get(row["asset"], [])
        out.append({**row, "giorno_dopo": next_day_verdict(row["direction"], _reference(row, closes),
                                                           row["when"], closes, now.date())})
    return out
