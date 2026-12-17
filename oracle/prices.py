"""Prices around a signal, for the forecast journal.

Prima fonte, se ci sono le credenziali CAPITAL_*: Capital.com (conto reale, sola lettura), prezzi CFD
a 1 minuto di oro, WTI e Brent. Ripiego: Yahoo Finance, futures continui.
Decisione del titolare del 16 dicembre 2026: da quella data il registro misura anche sui prezzi CFD.

A forecast is CORRETTA only when the price is on the predicted side both 30 and
60 minutes after the signal; a favourable move at 5 or 15 minutes alone does not
count. ERRATA when both are on the opposite side, otherwise INCERTA.
"""
from datetime import datetime, timedelta, timezone
import logging
import os

import requests

from . import net

SYMBOLS = {"Gold": "GC=F", "Copper": "HG=F", "Platinum": "PL=F", "WTI": "CL=F", "Brent": "BZ=F",
           "Wheat": "ZW=F", "Corn": "ZC=F", "Soybeans": "ZS=F", "Bitcoin": "BTC-USD"}
HORIZONS = (5, 15, 30, 60)
# Tolleranza della barra a 1 minuto, sia per il prezzo di riferimento sia per i suoi orizzonti.
# Con 3 minuti, il +60 mancava in quattro casi del 25 novembre per un buco di pochi minuti nei dati.
PRICE_TOLERANCE_S = 600
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
CAPITAL_URL = "https://api-capital.backend-capital.com/api/v1"
CAPITAL_EPICS = {"GC=F": "GOLD", "CL=F": "OIL_CRUDE", "BZ=F": "OIL_BRENT"}
FONTE_CAPITAL = "Capital.com"
FONTE_YAHOO = "Yahoo"
_capital_session: dict[str, str] = {}


def _capital_headers():
    key, identifier, password = (os.getenv(n, "").strip() for n in ("CAPITAL_API_KEY", "CAPITAL_IDENTIFIER",
                                                                   "CAPITAL_PASSWORD"))
    if not (key and identifier and password):
        return None
    if not _capital_session:
        resp = requests.post(f"{CAPITAL_URL}/session",
                             json={"identifier": identifier, "password": password, "encryptedPassword": False},
                             headers={"X-CAP-API-KEY": key, "Content-Type": "application/json",
                                      "User-Agent": net.BASE_USER_AGENT}, timeout=10)
        resp.raise_for_status()
        _capital_session.update({"X-CAP-API-KEY": key, "CST": resp.headers.get("CST", ""),
                                 "X-SECURITY-TOKEN": resp.headers.get("X-SECURITY-TOKEN", "")})
    return dict(_capital_session)


def capital_minute_bars(epic, start, end):
    """Punto medio bid/ask a 1 minuto di Capital.com, solo se copre tutta la finestra; altrimenti []."""
    headers = _capital_headers()
    if headers is None:
        return []
    try:
        resp = net.get(f"{CAPITAL_URL}/prices/{epic}", timeout=10, headers=headers, params={
            "resolution": "MINUTE", "max": 1000,
            "from": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
            "to": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")})
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 401:
            _capital_session.clear()   # sessione scaduta: il prossimo giro fa login di nuovo
        raise
    rows = []
    for candle in resp.json().get("prices", []):
        close = candle.get("closePrice") or {}
        if close.get("bid") is None or close.get("ask") is None:
            continue
        stamp = datetime.fromisoformat(candle["snapshotTimeUTC"]).replace(tzinfo=timezone.utc)
        rows.append((int(stamp.timestamp()), (float(close["bid"]) + float(close["ask"])) / 2))
    rows.sort()
    # Copertura: la prima barra non dopo l'inizio della finestra (più la tolleranza), l'ultima quasi alla fine.
    if not rows or rows[0][0] > start.timestamp() + PRICE_TOLERANCE_S or rows[-1][0] < end.timestamp() - 120:
        return []
    return rows


def capital_configured():
    return all(os.getenv(name, "").strip() for name in ("CAPITAL_API_KEY", "CAPITAL_IDENTIFIER", "CAPITAL_PASSWORD"))


def minute_bars_with_source(symbol, start, end):
    """Barre a 1 minuto e la fonte effettivamente usata (FONTE_CAPITAL o FONTE_YAHOO).

    Il ripiego su Yahoo non è mai silenzioso: se Capital è configurato ma non copre la finestra,
    o risponde con errore, lo si scrive nel log.
    """
    epic = CAPITAL_EPICS.get(symbol)
    if epic:
        try:
            bars = capital_minute_bars(epic, start, end)
        except Exception as exc:   # Capital non deve bloccare la misura: si ripiega su Yahoo
            logging.warning("[PRICE] capital symbol=%s error=%s: ripiego su Yahoo", symbol, type(exc).__name__)
            bars = []
        if bars:
            return bars, FONTE_CAPITAL
        if capital_configured():
            logging.warning("[PRICE] capital symbol=%s finestra %s-%s non coperta: ripiego su Yahoo",
                            symbol, start.isoformat(), end.isoformat())
    chart = net.get(CHART_URL.format(symbol=symbol), timeout=10, params={
        "interval": "1m", "period1": int(start.timestamp()), "period2": int(end.timestamp())}).json()["chart"]
    result = chart["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    bars = [(int(stamp), float(close)) for stamp, close in zip(result.get("timestamp") or [], closes)
            if close is not None and close > 0]
    return bars, FONTE_YAHOO


def minute_bars(symbol, start, end):
    return minute_bars_with_source(symbol, start, end)[0]


def price_at(bars, when, tolerance=PRICE_TOLERANCE_S):
    """Last close at or before `when`, if it is no older than `tolerance` seconds."""
    target = when.timestamp()
    prior = [(stamp, close) for stamp, close in bars if stamp <= target]
    return prior[-1][1] if prior and target - prior[-1][0] <= tolerance else None


def outcome(direction, path):
    sign = 1 if direction == "LONG" else -1
    moves = [path.get(f"{minutes}m") for minutes in (30, 60)]
    if path.get("signal") is None or None in moves:
        return "PREZZI MANCANTI"
    if all(sign * (value - path["signal"]) > 0 for value in moves):
        return "CORRETTA"
    if all(sign * (value - path["signal"]) < 0 for value in moves):
        return "ERRATA"
    return "INCERTA"


def evaluate(directions, signal_at, levels=None):
    from .levels import outcome as tp_sl_outcome
    levels = levels or {}
    result = {}
    for asset, direction in directions.items():
        if direction not in {"LONG", "SHORT"} or asset not in SYMBOLS:
            continue
        try:
            bars, fonte = minute_bars_with_source(SYMBOLS[asset], signal_at - timedelta(minutes=10),
                                                  signal_at + timedelta(minutes=max(HORIZONS) + 5))
        except Exception as exc:
            logging.warning("[PRICE] asset=%s error=%s", asset, type(exc).__name__)
            bars, fonte = [], None
        path = {"signal": price_at(bars, signal_at)}
        for minutes in HORIZONS:
            path[f"{minutes}m"] = price_at(bars, signal_at + timedelta(minutes=minutes))
        # La fonte resta nel registro: un confronto tra periodi va fatto solo a parità di fonte.
        result[asset] = {"direction": direction, "prices": path, "outcome": outcome(direction, path),
                         "fonte": fonte}
        if asset in levels:
            result[asset]["tp_sl"] = tp_sl_outcome(direction, levels[asset], bars, signal_at)
    return result
