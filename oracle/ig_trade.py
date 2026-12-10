"""Segnali di Stella Rossa sul conto DEMO IG, con le stesse regole di Gagarin.

Regole approvate:
* Pool = 200 EUR base più i risultati chiusi su IG. Ogni operazione usa il 25% del pool
  come margine.
* Una sola posizione alla volta su tutto il conto.
* Uscita: stop e target sul server IG; se nessuno dei due scatta entro 60 minuti,
  chiusura a mercato dal bot.
* Strumenti: quelli del calendario con un epic IG verificato. Un segnale non viene
  eseguito se il margine minimo IG supera il budget, se il prezzo IG è lontano dal
  livello del segnale o se il mercato non è negoziabile. Ogni scarto è scritto su Telegram.

Il modulo non apre nulla senza IG_TRADING=on e secret completi (vedi oracle/ig.py).
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import ig, storage
from .levels import eurusd
from .notify import send_telegram

BASE_EUR = 200.0
STAKE_FRACTION = 0.25
MAX_HOLD = timedelta(minutes=60)
# Il prezzo IG deve stare entro questa frazione dello stop dal livello del segnale.
STALE_FRACTION = 0.5
STATE_KEY = "ig:open"
LEDGER_KEY = "ig:ledger"
MAINTAIN_KEY = "ig:last_maintain"
MAINTAIN_EVERY = timedelta(minutes=5)


@dataclass(frozen=True)
class Market:
    epic: str
    # Unità IG per unità del segnale: oro in $ = 1; petrolio in centesimi = 100;
    # rame LME in $/t su COMEX in $/lb = 2204.62.
    factor: float
    currency: str = "USD"
    expiry: str = "-"


# Solo epic a scadenza continua con prezzo nella stessa scala del segnale Stella.
# Esclusi per ora: platino, grano, mais e soia (future con scadenza, da agganciare
# all'epic corretto) e bitcoin (regole non ancora lette).
MARKETS = {
    "Gold": Market("CS.D.CFEGOLD.CEB.IP", 1.0),
    "WTI": Market("CC.D.CL.UEB.IP", 100.0),
    "Brent": Market("CC.D.LCO.UNC.IP", 100.0),
    "Copper": Market("CS.D.COPPER.CFD.IP", 2204.62),
}
ORDER = ("Gold", "WTI", "Brent", "Copper")


def plan_size(budget_eur, price, value_per_pip, margin_pct, min_size, eurusd_rate):
    """Taglia IG e margine in EUR, arrotondando per difetto al passo minimo.

    Restituisce (None, margine_minimo_EUR) se il margine minimo supera il budget.
    """
    margin_per_unit_eur = price * value_per_pip * margin_pct / 100 / eurusd_rate
    min_margin = margin_per_unit_eur * min_size
    steps = math.floor(budget_eur / min_margin + 1e-9)
    if steps < 1:
        return None, min_margin
    size = round(steps * min_size, 6)
    return size, size * margin_per_unit_eur


def distances(level, market):
    """Stop e target in punti IG (unità IG), arrotondati al centesimo."""
    return round(level["stop_dist"] * market.factor, 2), round(level["target_dist"] * market.factor, 2)


def price_matches(mid_ig, level, market):
    """True se il prezzo IG, riportato nell'unità del segnale, è vicino al livello del segnale."""
    return abs(mid_ig / market.factor - level["price"]) <= STALE_FRACTION * level["stop_dist"]


def parse_eur(text):
    """Importo in EUR da una stringa IG tipo 'EUR 12.34' o '-EUR 3,50'. None se non è EUR."""
    raw = str(text or "").replace("−", "-")
    if "EUR" not in raw.upper() and "€" not in raw:
        return None
    match = re.search(r"\d+(?:[.,]\d+)?", raw)
    if not match:
        return None
    value = float(match.group(0).replace(",", "."))
    return -value if "-" in raw else value


def levels_in_price(level, direction):
    """Stop e target nell'unità del segnale (es. $ per oro), dal lato giusto della direzione."""
    sign = 1 if direction == "LONG" else -1
    return (round(level["price"] - sign * level["stop_dist"], 2),
            round(level["price"] + sign * level["target_dist"], 2))


def _utc(stamp: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _say(text: str) -> None:
    send_telegram("IG demo · " + text)


def _enabled():
    try:
        return ig.config()
    except ig.IGError as exc:
        logging.error("[IG] %s", exc)
        return None


def _connect(cfg):
    client = ig.IGClient(cfg)
    client.login()
    return client


def pool_eur(ledger=None):
    ledger = ledger if ledger is not None else storage.load(LEDGER_KEY) or {}
    return BASE_EUR + float(ledger.get("realized_eur", 0.0))


def refresh_ledger(client, now):
    """Somma i risultati EUR delle operazioni chiuse dopo l'avvio, senza contarle due volte."""
    ledger = storage.load(LEDGER_KEY) or {"started": now.isoformat(), "seen": [], "realized_eur": 0.0}
    started = _utc(ledger["started"])
    seen = set(ledger["seen"])
    for row in client.transactions():
        reference = row.get("reference")
        if not reference or reference in seen or row.get("cashTransaction"):
            continue
        seen.add(reference)
        when = _utc(row.get("dateUtc") or "")
        if started and when and when < started:
            continue
        profit = parse_eur(row.get("profitAndLoss"))
        if profit is None:
            logging.warning("[IG] risultato non in EUR, non conteggiato: ref=%s", reference)
            continue
        ledger["realized_eur"] = round(ledger["realized_eur"] + profit, 2)
    ledger["seen"] = sorted(seen)
    storage.save(LEDGER_KEY, ledger)
    return ledger


def _open(client, asset, direction, level, pool, now):
    """Apre l'operazione se il segnale passa tutti i controlli. Restituisce (aperta, messaggio)."""
    market = MARKETS[asset]
    info = client.market(market.epic)
    if info["status"] != "TRADEABLE":
        return False, f"{asset}: mercato IG non negoziabile ({info['status']})"
    needed = ("bid", "offer", "value_of_one_pip", "margin_factor_pct", "min_deal_size")
    if any(info.get(key) is None for key in needed):
        return False, f"{asset}: regole IG incomplete, nessun ordine"
    mid = (info["bid"] + info["offer"]) / 2
    if not price_matches(mid, level, market):
        return False, (f"{asset}: prezzo IG {mid / market.factor:.2f} lontano dal segnale "
                       f"{level['price']:.2f}")
    fx = eurusd()
    if not fx:
        return False, f"{asset}: cambio EUR/USD non disponibile"
    budget = pool * STAKE_FRACTION
    size, margin = plan_size(budget, mid, info["value_of_one_pip"], info["margin_factor_pct"],
                             info["min_deal_size"], fx)
    if size is None:
        return False, (f"{asset}: taglia minima IG {info['min_deal_size']} richiede "
                       f"{margin:.0f} €, budget {budget:.0f} €")
    stop, target = distances(level, market)
    floor = info["min_stop_distance"] or 0
    if stop < floor or target < floor:
        return False, f"{asset}: stop o target sotto la distanza minima IG ({floor})"

    reference = "STL" + now.strftime("%y%m%d%H%M%S")
    side = "BUY" if direction == "LONG" else "SELL"
    body = {"currencyCode": market.currency, "dealReference": reference, "direction": side,
            "epic": market.epic, "expiry": market.expiry, "forceOpen": True,
            "guaranteedStop": False, "orderType": "MARKET", "size": size,
            "stopDistance": stop, "limitDistance": target}
    client.open_position(body)
    # Salvo lo stato subito dopo l'ordine: se la conferma tarda, il bot ritrova la posizione.
    state = {"asset": asset, "epic": market.epic, "direction": side, "size": size,
             "dealReference": reference, "dealId": None, "opened_at": now.isoformat()}
    storage.save(STATE_KEY, state)
    confirm = client.confirm(reference)
    if confirm.get("dealStatus") == "REJECTED":
        storage.save(STATE_KEY, None)
        return False, f"{asset}: ordine rifiutato ({confirm.get('reason') or 'motivo non indicato'})"
    state["dealId"] = confirm.get("dealId")
    storage.save(STATE_KEY, state)
    stop_price, target_price = levels_in_price(level, direction)
    return True, (f"{asset} {side} {size} a {mid / market.factor:.2f} IG; stop {stop_price:.2f}, "
                  f"target {target_price:.2f} (prezzi del segnale); margine circa {margin:.1f} € "
                  f"su budget {budget:.1f} €")


def on_signal(event_id, directions, levels, now):
    """Chiamata dopo il messaggio di un segnale. Apre al massimo una posizione."""
    cfg = _enabled()
    if cfg is None or not levels:
        return
    client = _connect(cfg)
    ledger = refresh_ledger(client, now)
    if storage.load(STATE_KEY):
        _say(f"segnale {event_id} non eseguito: c'è già una posizione aperta")
        return
    if client.positions():
        _say(f"segnale {event_id} non eseguito: il conto ha già una posizione aperta")
        return
    pool = pool_eur(ledger)
    reasons = []
    for asset in ORDER:
        direction = directions.get(asset)
        if asset not in levels or direction not in ("LONG", "SHORT"):
            continue
        opened, text = _open(client, asset, direction, levels[asset], pool, now)
        if opened:
            _say(f"aperta (evento {event_id}): {text}. Pool {pool:.2f} €, uscita a 60 minuti.")
            return
        reasons.append(text)
    if reasons:
        _say(f"segnale {event_id} non eseguito: " + "; ".join(reasons))


def maintain(now):
    """Chiude le posizioni scadute a 60 minuti e aggiorna il pool. Al massimo ogni 5 minuti."""
    cfg = _enabled()
    if cfg is None:
        return
    last = _utc(storage.load(MAINTAIN_KEY) or "")
    if last and now - last < MAINTAIN_EVERY:
        return
    storage.save(MAINTAIN_KEY, now.isoformat())
    client = _connect(cfg)
    state = storage.load(STATE_KEY)
    if state:
        opened = _utc(state["opened_at"])
        age = now - opened if opened else timedelta(0)
        open_now = [p for p in client.positions() if p["epic"] == state["epic"]]
        if state.get("dealId") is None and open_now:
            state["dealId"] = open_now[0]["dealId"]
            storage.save(STATE_KEY, state)
        if not open_now:
            if state.get("dealId") is not None or age > timedelta(minutes=5):
                _say(f"{state['asset']}: posizione chiusa da stop o target")
                storage.save(STATE_KEY, None)
            # Senza dealId e con meno di 5 minuti, la posizione potrebbe non essere ancora visibile.
        elif age >= MAX_HOLD:
            close_side = "SELL" if state["direction"] == "BUY" else "BUY"
            client.close_position({"dealId": state["dealId"], "direction": close_side,
                                   "size": state["size"], "orderType": "MARKET"})
            _say(f"{state['asset']}: chiusa a 60 minuti")
            storage.save(STATE_KEY, None)
    refresh_ledger(client, now)
