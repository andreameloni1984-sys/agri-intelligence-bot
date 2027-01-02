"""Segnali di Stella Rossa eseguiti sul conto DEMO IG: ogni segnale apre una posizione.

Regole:
* Capitale = 200 EUR più i risultati chiusi su IG. Ogni nuova operazione usa il 25% del
  capitale ancora libero, cioè non impegnato nei margini delle posizioni aperte.
* LONG = acquisto, SHORT = vendita. Più posizioni possono restare aperte insieme.
* Ingresso al prezzo IG del momento; stop e target sono le distanze del segnale, misurate
  dal prezzo di ingresso. Stop e target stanno sul server IG.
* Dopo 60 minuti, se nessuno dei due è scattato, il bot chiude la posizione a mercato.
* Il mercato deve essere negoziabile secondo IG (orari di apertura); altrimenti il segnale
  resta segnalato e l'ordine viene scritto su Telegram come non eseguito.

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
PENDING_DEAL_AFTER = timedelta(minutes=5)
TRADES_KEY = "ig:trades"
# Ogni coppia evento:asset già eseguita. Resta anche dopo la chiusura della posizione, così un
# segnale non apre due volte lo stesso ordine se lo stato viene ricaricato da una copia vecchia.
OPENED_KEY = "ig:segnali_eseguiti"
LEDGER_KEY = "ig:ledger"
REGISTRY_KEY = "ig:registro"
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


def _trades() -> list[dict]:
    return storage.load(TRADES_KEY) or []


REGISTRY_FIELDS = ("reference", "dateUtc", "openDateUtc", "instrumentName", "period",
                   "transactionType", "size", "openLevel", "closeLevel", "profitAndLoss",
                   "currency", "cashTransaction")


def _log(now, tipo, **campi):
    """Registro di tutto ciò che il bot IG decide o osserva: valutazioni, ordini, chiusure, conto."""
    registro = storage.load(REGISTRY_KEY) or []
    registro.append({"quando": now.isoformat(), "tipo": tipo, **campi})
    storage.save(REGISTRY_KEY, registro)


def _riga(row):
    return {campo: row.get(campo) for campo in REGISTRY_FIELDS}


def _posizione(trade):
    return {"asset": trade.get("asset"), "dealId": trade.get("dealId"),
            "dealReference": trade.get("dealReference"), "direzione": trade.get("direction"),
            "size": trade.get("size"), "margin_eur": trade.get("margin_eur"),
            "entry_ig": trade.get("entry_ig"), "aperta_il": trade.get("opened_at")}


def pool_eur(ledger=None):
    ledger = ledger if ledger is not None else storage.load(LEDGER_KEY) or {}
    return BASE_EUR + float(ledger.get("realized_eur", 0.0))


def free_eur(pool, trades):
    """Capitale non impegnato: pool meno i margini delle posizioni aperte."""
    return pool - sum(float(t.get("margin_eur", 0.0)) for t in trades)


def refresh_ledger(client, now):
    """Somma i risultati EUR delle operazioni chiuse dopo l'avvio, senza contarle due volte."""
    ledger = storage.load(LEDGER_KEY) or {"started": now.isoformat(), "seen": [], "realized_eur": 0.0}
    started = _utc(ledger["started"])
    seen = set(ledger["seen"])
    for row in client.transactions():
        reference = row.get("reference")
        if not reference or reference in seen:
            continue
        seen.add(reference)
        when = _utc(row.get("dateUtc") or "")
        if started and when and when < started:
            continue
        _log(now, "movimento_conto" if row.get("cashTransaction") else "transazione", riga=_riga(row))
        if row.get("cashTransaction"):
            continue
        profit = parse_eur(row.get("profitAndLoss"))
        if profit is None:
            logging.warning("[IG] risultato non in EUR, non conteggiato: ref=%s", reference)
            continue
        ledger["realized_eur"] = round(ledger["realized_eur"] + profit, 2)
    ledger["seen"] = sorted(seen)
    storage.save(LEDGER_KEY, ledger)
    return ledger


def _open(client, asset, direction, level, budget, now, registro=None):
    """Apre l'operazione con il budget dato. Restituisce (aperta, testo, margine, stato)."""
    market = MARKETS[asset]
    info = client.market(market.epic)
    if registro is not None:
        # Lo snapshot IG cambia in tempo reale: si registra quello letto per decidere l'ordine.
        registro.update({"bid_ig": info.get("bid"), "offer_ig": info.get("offer"),
                         "snapshot_ig_ora": info.get("update_time"), "letto_alle": now.isoformat(),
                         "stato_mercato": info.get("status")})
    if info["status"] != "TRADEABLE":
        return False, f"{asset} non negoziabile ora ({info['status']})", 0.0, None
    needed = ("bid", "offer", "value_of_one_pip", "margin_factor_pct", "min_deal_size")
    if any(info.get(key) is None for key in needed):
        return False, f"{asset}: regole IG incomplete", 0.0, None
    fx = eurusd()
    if not fx:
        return False, f"{asset}: cambio EUR/USD non disponibile", 0.0, None
    mid = (info["bid"] + info["offer"]) / 2
    size, margin = plan_size(budget, mid, info["value_of_one_pip"], info["margin_factor_pct"],
                             info["min_deal_size"], fx)
    if size is None:
        return False, (f"{asset}: taglia minima IG {info['min_deal_size']} richiede circa "
                       f"{margin:.0f} €, budget {budget:.0f} €"), 0.0, None
    stop, target = distances(level, market)
    floor = info["min_stop_distance"] or 0
    if stop < floor or target < floor:
        return False, f"{asset}: stop o target sotto la distanza minima IG ({floor})", 0.0, None

    reference = "STL" + now.strftime("%y%m%d%H%M%S%f")[:15]
    side = "BUY" if direction == "LONG" else "SELL"
    body = {"currencyCode": market.currency, "dealReference": reference, "direction": side,
            "epic": market.epic, "expiry": market.expiry, "forceOpen": True,
            "guaranteedStop": False, "orderType": "MARKET", "size": size,
            "stopDistance": stop, "limitDistance": target}
    client.open_position(body)
    state = {"asset": asset, "epic": market.epic, "direction": side, "size": size,
             "margin_eur": round(margin, 2), "dealReference": reference, "dealId": None,
             "entry_ig": round(mid / market.factor, 4), "signal_price": level["price"],
             "opened_at": now.isoformat()}
    try:
        confirm = client.confirm(reference)
    except ig.IGError:
        # L'ordine è partito: se la conferma non arriva, maintain() recupera il dealId dopo.
        confirm = {}
    if confirm.get("dealStatus") == "REJECTED":
        return False, f"{asset}: ordine rifiutato ({confirm.get('reason') or 'motivo non indicato'})", 0.0, None
    state["dealId"] = confirm.get("dealId")
    text = (f"{asset} {'acquisto' if side == 'BUY' else 'vendita'} {size} a {state['entry_ig']} IG; "
            f"margine circa {margin:.1f} €")
    return True, text, margin, state


def on_signal(event_id, directions, levels, now):
    """Chiamata dopo il messaggio di un segnale: apre una posizione per ogni asset con direzione."""
    cfg = _enabled()
    if cfg is None:
        return
    _log(now, "evento", evento=event_id, direzioni=directions, livelli=levels or {})
    if not levels:
        # Senza livelli nessun ordine: lo scrive su Telegram, altrimenti il segnale sparisce in silenzio.
        attesi = [a for a in ORDER if directions.get(a) in ("LONG", "SHORT")]
        if attesi:
            _say(f"evento {event_id}; nessun ordine: prezzi non disponibili per {', '.join(attesi)}")
        return
    client = _connect(cfg)
    ledger = refresh_ledger(client, now)
    trades = _trades()
    eseguiti = set(storage.load(OPENED_KEY) or [])
    free = free_eur(pool_eur(ledger), trades)
    lines = []
    for asset in ORDER:
        direction = directions.get(asset)
        if direction not in ("LONG", "SHORT"):
            _log(now, "valutazione", evento=event_id, asset=asset, direzione=direction, esito="nessun segnale")
            continue
        if asset not in levels:
            _log(now, "valutazione", evento=event_id, asset=asset, direzione=direction, esito="senza livelli")
            lines.append(f"non eseguita: {asset}, prezzo non disponibile")
            continue
        chiave = f"{event_id}:{asset}"
        if chiave in eseguiti:
            _log(now, "valutazione", evento=event_id, asset=asset, direzione=direction, esito="gia eseguito")
            continue
        budget = free * STAKE_FRACTION
        snap = {}
        opened, text, margin, state = _open(client, asset, direction, levels[asset], budget, now, registro=snap)
        dati = {"evento": event_id, "asset": asset, "direzione": direction,
                "capitale_libero_eur": round(free, 2), "budget_eur": round(budget, 2),
                "livello_segnale": levels[asset]}
        if opened:
            trades.append(state)
            storage.save(TRADES_KEY, trades)
            eseguiti.add(chiave)
            storage.save(OPENED_KEY, sorted(eseguiti))
            free -= margin
            lines.append("aperta: " + text)
            _log(now, "ordine", **{**dati, **snap, **_posizione(state), "esito": "aperta", "testo": text})
        else:
            lines.append("non eseguita: " + text)
            _log(now, "ordine", **{**dati, **snap, "esito": "non eseguita", "motivo": text})
    if lines:
        _say(f"evento {event_id}; capitale libero {free:.0f} €. " + " | ".join(lines))


def maintain(now):
    """Chiude a 60 minuti le posizioni aperte dal bot e aggiorna il capitale. Al massimo ogni 5 minuti."""
    cfg = _enabled()
    if cfg is None:
        return
    last = _utc(storage.load(MAINTAIN_KEY) or "")
    if last and now - last < MAINTAIN_EVERY:
        return
    storage.save(MAINTAIN_KEY, now.isoformat())
    client = _connect(cfg)
    trades = _trades()
    if trades:
        open_deals = {p["dealId"] for p in client.positions()}
        kept = []
        for trade in trades:
            age = now - (_utc(trade["opened_at"]) or now)
            if trade.get("dealId") is None:
                try:
                    trade["dealId"] = client.confirm(trade["dealReference"]).get("dealId")
                except ig.IGError:
                    trade["dealId"] = None
            if trade.get("dealId") is None:
                if age > PENDING_DEAL_AFTER:
                    _say(f"{trade['asset']}: ordine senza conferma, riga scartata")
                    _log(now, "ordine_senza_conferma", **_posizione(trade))
                else:
                    kept.append(trade)
                continue
            if trade["dealId"] not in open_deals:
                _say(f"{trade['asset']}: posizione chiusa da stop o target")
                _log(now, "chiusura", motivo="stop o target", **_posizione(trade))
                continue
            if age >= MAX_HOLD:
                close_side = "SELL" if trade["direction"] == "BUY" else "BUY"
                try:
                    client.close_position({"dealId": trade["dealId"], "direction": close_side,
                                           "size": trade["size"], "orderType": "MARKET"})
                except ig.IGError as exc:
                    logging.error("[IG] chiusura fallita: %s", exc)
                    _log(now, "errore_chiusura", errore=str(exc), **_posizione(trade))
                    kept.append(trade)
                    continue
                _say(f"{trade['asset']}: chiusa a 60 minuti")
                _log(now, "chiusura", motivo="60 minuti", **_posizione(trade))
                continue
            kept.append(trade)
        storage.save(TRADES_KEY, kept)
    refresh_ledger(client, now)
