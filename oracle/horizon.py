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


def verdict(direction, reference, signal_at, closes):
    """La chiusura del primo giorno utile dopo 30 giorni è dalla parte indicata rispetto a `reference`?"""
    target = (signal_at + timedelta(days=HORIZON_DAYS)).date()
    later = [(day, close) for day, close in closes if day >= target]
    if reference is None or not later or (later[0][0] - target).days > TOLERANCE_DAYS:
        return {"outcome": SENZA_PREZZO}
    day, close = later[0]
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


def one_month_rows(entries, now, fetch=daily_closes, window_days=7):
    """Segnali di 30–37 giorni fa, ognuno con l'esito a un mese."""
    latest = now - timedelta(days=HORIZON_DAYS)
    earliest = latest - timedelta(days=window_days)
    due = [row for row in signal_rows(entries) if earliest <= row["when"] <= latest]
    closes_by_asset = {}
    for asset in {row["asset"] for row in due}:
        closes = []
        symbol = SYMBOLS.get(asset)
        if symbol:
            whens = [row["when"] for row in due if row["asset"] == asset]
            try:
                closes = fetch(symbol, min(whens) - timedelta(days=2),
                               max(whens) + timedelta(days=HORIZON_DAYS + TOLERANCE_DAYS + 2))
            except Exception as exc:   # un dato mancante non deve bloccare il pagellino
                logging.warning("[HORIZON] asset=%s error=%s", asset, type(exc).__name__)
        closes_by_asset[asset] = closes
    out = []
    for row in due:
        closes = closes_by_asset.get(row["asset"], [])
        reference = row["reference"]
        if reference is None:   # senza il prezzo a 1 minuto, si usa la chiusura del giorno del segnale
            same_day = [close for day, close in closes if day == row["when"].date()]
            reference = same_day[0] if same_day else None
        out.append({**row, "mese": verdict(row["direction"], reference, row["when"], closes)})
    return out
