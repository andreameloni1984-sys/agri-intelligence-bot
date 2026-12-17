"""INTRADAY 5-15: multi-market, paper-only technical scanner.

Yahoo Finance 1-minute candles are used as indicative reference data. This module
never submits orders and never connects to a broker. Signals require manual
spread/contract verification at the user's execution venue.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import logging
from zoneinfo import ZoneInfo

from . import net, storage
from .notify import send_telegram

ROME = ZoneInfo("Europe/Rome")
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
MAX_DAILY_SIGNALS = 3
MIN_SCORE = 75
MAX_BAR_AGE_SECONDS = 240

# Broad starter universe: commodities, equity indices and crypto.
# Silver and EUR/USD, GBP/USD are intentionally excluded from the initial list.
INSTRUMENTS = {
    "ORO": "GC=F",
    "RAME": "HG=F",
    "PLATINO": "PL=F",
    "WTI": "CL=F",
    "BRENT": "BZ=F",
    "GRANO": "ZW=F",
    "MAIS": "ZC=F",
    "SOIA": "ZS=F",
    "NASDAQ 100": "NQ=F",
    "S&P 500": "ES=F",
    "DAX 40": "^GDAXI",
    "DOW 30": "YM=F",
    "USD/JPY": "JPY=X",
    "AUD/USD": "AUDUSD=X",
    "USD/CAD": "CAD=X",
    "USD/CHF": "CHF=X",
    "NZD/USD": "NZDUSD=X",
    "BITCOIN": "BTC-USD",
    "ETHEREUM": "ETH-USD",
    "SOLANA": "SOL-USD",
}


def fetch_one_minute(symbol: str):
    """Return one-minute OHLCV rows and the exchange timezone from Yahoo Finance."""
    response = net.get(
        CHART_URL.format(symbol=symbol),
        timeout=15,
        params={"range": "5d", "interval": "1m", "includePrePost": "true"},
    ).json()
    chart = response.get("chart", {})
    if chart.get("error"):
        raise ValueError(f"Yahoo error: {chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise ValueError("Yahoo returned no chart data")
    result = results[0]
    quote = (result.get("indicators", {}).get("quote") or [{}])[0]
    timestamps = result.get("timestamp") or []
    rows = []
    for i, stamp in enumerate(timestamps):
        try:
            op = quote["open"][i]
            hi = quote["high"][i]
            lo = quote["low"][i]
            cl = quote["close"][i]
            vol = (quote.get("volume") or [None] * len(timestamps))[i]
            if None in (op, hi, lo, cl):
                continue
            rows.append({
                "ts": int(stamp), "open": float(op), "high": float(hi),
                "low": float(lo), "close": float(cl),
                "volume": max(0.0, float(vol or 0.0)),
            })
        except (IndexError, KeyError, TypeError, ValueError):
            continue
    if len(rows) < 100:
        raise ValueError(f"Insufficient 1m history: {len(rows)} bars")
    timezone_name = result.get("meta", {}).get("exchangeTimezoneName") or "UTC"
    return rows, timezone_name


def aggregate(rows, minutes: int, now: datetime | None = None):
    """Aggregate 1m bars into completed UTC-aligned candles; discard the open candle."""
    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    width = minutes * 60
    buckets = {}
    for row in rows:
        key = (row["ts"] // width) * width
        if key + width > now_ts:
            continue
        if key not in buckets:
            buckets[key] = {
                "ts": key, "open": row["open"], "high": row["high"],
                "low": row["low"], "close": row["close"], "volume": row["volume"],
            }
        else:
            bar = buckets[key]
            bar["high"] = max(bar["high"], row["high"])
            bar["low"] = min(bar["low"], row["low"])
            bar["close"] = row["close"]
            bar["volume"] += row["volume"]
    return [buckets[key] for key in sorted(buckets)]


def ema(values, period: int):
    if len(values) < period:
        return [None] * len(values)
    result = [None] * (period - 1)
    seed = sum(values[:period]) / period
    result.append(seed)
    alpha = 2.0 / (period + 1.0)
    for value in values[period:]:
        result.append(value * alpha + result[-1] * (1.0 - alpha))
    return result


def rsi(values, period: int = 14):
    if len(values) <= period:
        return None
    gains, losses = [], []
    for previous, current in zip(values[-period - 1:-1], values[-period:]):
        change = current - previous
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def atr(bars, period: int = 14):
    if len(bars) <= period:
        return None
    ranges = []
    for previous, current in zip(bars[-period - 1:-1], bars[-period:]):
        ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        ))
    return sum(ranges) / period


def session_vwap(bars, timezone_name: str):
    """Session VWAP; when Yahoo has no volume, return an explicitly labelled mean-price proxy."""
    try:
        exchange_tz = ZoneInfo(timezone_name)
    except Exception:
        exchange_tz = timezone.utc
    if not bars:
        return None, "unavailable"
    session_date = datetime.fromtimestamp(bars[-1]["ts"], exchange_tz).date()
    session = [bar for bar in bars
               if datetime.fromtimestamp(bar["ts"], exchange_tz).date() == session_date]
    total_volume = sum(bar["volume"] for bar in session)
    if total_volume > 0:
        return (sum(((b["high"] + b["low"] + b["close"]) / 3) * b["volume"]
                    for b in session) / total_volume, "VWAP")
    return (sum((b["high"] + b["low"] + b["close"]) / 3 for b in session) / len(session),
            "media-sessione-proxy")


def trade_levels(direction: str, entry: float, atr_value: float, recent_bars):
    """ATR stop widened to structural extreme; reject excessively wide stops."""
    if direction == "LONG":
        stop = min(min(b["low"] for b in recent_bars), entry - 1.2 * atr_value)
        risk = entry - stop
        if risk <= 0 or risk > 2.5 * atr_value:
            return None
        return {"entry": entry, "sl": stop, "tp1": entry + 1.5 * risk,
                "tp2": entry + 2.0 * risk, "risk": risk}
    stop = max(max(b["high"] for b in recent_bars), entry + 1.2 * atr_value)
    risk = stop - entry
    if risk <= 0 or risk > 2.5 * atr_value:
        return None
    return {"entry": entry, "sl": stop, "tp1": entry - 1.5 * risk,
            "tp2": entry - 2.0 * risk, "risk": risk}


def score_setup(direction, bars5, bars15, vwap_value, atr_value, last_bar_age):
    """Return a transparent 0-100 quality score and its component breakdown."""
    closes5 = [b["close"] for b in bars5]
    closes15 = [b["close"] for b in bars15]
    e9 = ema(closes5, 9)[-1]
    e21 = ema(closes5, 21)[-1]
    e20_15 = ema(closes15, 20)[-1]
    e50_15 = ema(closes15, 50)[-1]
    last = bars5[-1]
    previous = bars5[-2]
    strength = rsi(closes5, 14)
    components = {"trend_15m": 0, "ema_5m": 0, "vwap": 0, "rsi": 0,
                  "volatilita": 0, "pattern": 0, "qualita_dati": 0}

    if None not in (e20_15, e50_15):
        aligned = (e20_15 > e50_15 and closes15[-1] > e20_15) if direction == "LONG" else (
            e20_15 < e50_15 and closes15[-1] < e20_15)
        components["trend_15m"] = 20 if aligned else 0
    if None not in (e9, e21):
        aligned = (e9 > e21 and last["close"] > e21) if direction == "LONG" else (
            e9 < e21 and last["close"] < e21)
        components["ema_5m"] = 15 if aligned else 0
    if vwap_value is not None:
        aligned = last["close"] > vwap_value if direction == "LONG" else last["close"] < vwap_value
        components["vwap"] = 15 if aligned else 0
    if strength is not None:
        if direction == "LONG":
            components["rsi"] = 10 if 52 <= strength <= 68 else 7 if 48 <= strength <= 72 else 0
        else:
            components["rsi"] = 10 if 32 <= strength <= 48 else 7 if 28 <= strength <= 52 else 0
    atr_pct = atr_value / last["close"] if atr_value and last["close"] else 0
    components["volatilita"] = 15 if 0.0002 <= atr_pct <= 0.008 else (
        8 if 0.0001 <= atr_pct <= 0.012 else 0)

    lookback = bars5[-4:-1]
    if lookback and atr_value:
        if direction == "LONG":
            pullback = min(b["low"] for b in lookback) <= e21 + 0.25 * atr_value
            confirm = last["close"] > previous["high"] and last["close"] > last["open"]
        else:
            pullback = max(b["high"] for b in lookback) >= e21 - 0.25 * atr_value
            confirm = last["close"] < previous["low"] and last["close"] < last["open"]
        components["pattern"] = 15 if pullback and confirm else 0

    components["qualita_dati"] = 10 if last_bar_age <= MAX_BAR_AGE_SECONDS else 0
    return sum(components.values()), components, strength, atr_pct


def analyse_instrument(name: str, symbol: str, now: datetime | None = None):
    now = now or datetime.now(timezone.utc)
    one_minute, exchange_tz = fetch_one_minute(symbol)
    bars5 = aggregate(one_minute, 5, now)
    bars15 = aggregate(one_minute, 15, now)
    if len(bars5) < 60 or len(bars15) < 55:
        raise ValueError("Not enough completed 5m/15m candles")
    last = bars5[-1]
    age = now.timestamp() - (last["ts"] + 5 * 60)
    atr_value = atr(bars5, 14)
    vwap_value, vwap_label = session_vwap(one_minute, exchange_tz)
    if not atr_value or not vwap_value:
        raise ValueError("ATR/VWAP not available")
    if age > MAX_BAR_AGE_SECONDS:
        raise ValueError(f"Stale price data: last completed 5m candle is {age:.0f}s old")

    current_price = one_minute[-1]["close"]
    candidates = []
    for direction in ("LONG", "SHORT"):
        score, components, strength, atr_pct = score_setup(
            direction, bars5, bars15, vwap_value, atr_value, age)
        if score < MIN_SCORE:
            continue
        trigger_pad = max(atr_value * 0.02, last["close"] * 0.00001)
        entry = last["high"] + trigger_pad if direction == "LONG" else last["low"] - trigger_pad
        # Do not publish a trigger that the latest available 1m price has already crossed.
        if (direction == "LONG" and current_price >= entry) or (
                direction == "SHORT" and current_price <= entry):
            continue
        levels = trade_levels(direction, entry, atr_value, bars5[-3:])
        if not levels:
            continue
        candidates.append({
            "instrument": name, "symbol": symbol, "direction": direction,
            "score": score, "components": components, "entry": levels["entry"],
            "sl": levels["sl"], "tp1": levels["tp1"], "tp2": levels["tp2"],
            "risk": levels["risk"], "rsi": strength, "atr": atr_value,
            "last_price": current_price,
            "atr_pct": atr_pct * 100, "vwap": vwap_value, "vwap_label": vwap_label,
            "bar_time": datetime.fromtimestamp(last["ts"] + 5 * 60, timezone.utc).isoformat(),
            "data_source": "Yahoo Finance · candele 1m aggregate",
            "spread_check": "NON DISPONIBILE — verificare sul broker",
        })
    return candidates


def _db_init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS intraday_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_date TEXT NOT NULL,
        symbol TEXT NOT NULL,
        direction TEXT NOT NULL,
        score INTEGER NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL,
        delivery TEXT NOT NULL DEFAULT 'pending',
        UNIQUE(trade_date, symbol)
    )""")


def reserve_daily_signals(candidates, now: datetime | None = None, limit=MAX_DAILY_SIGNALS):
    """Persist at most N unique instruments per Rome calendar day."""
    now = now or datetime.now(timezone.utc)
    trade_date = now.astimezone(ROME).date().isoformat()
    selected = []
    with storage.connect() as db:
        _db_init(db)
        existing = db.execute(
            "SELECT symbol FROM intraday_signals WHERE trade_date=?", (trade_date,)
        ).fetchall()
        used = {row[0] for row in existing}
        count = len(used)
        for candidate in sorted(candidates, key=lambda item: item["score"], reverse=True):
            if count >= limit:
                break
            if candidate["symbol"] in used:
                continue
            cursor = db.execute(
                """INSERT OR IGNORE INTO intraday_signals
                   (trade_date,symbol,direction,score,payload,created_at,delivery)
                   VALUES (?,?,?,?,?,?,?)""",
                (trade_date, candidate["symbol"], candidate["direction"], candidate["score"],
                 json.dumps(candidate, ensure_ascii=False), now.isoformat(), "pending"),
            )
            if cursor.rowcount:
                selected.append(candidate)
                used.add(candidate["symbol"])
                count += 1
    return selected


def format_signal(signal):
    direction_icon = "🟢" if signal["direction"] == "LONG" else "🔴"
    return "\n".join([
        "☭ STELLA ROSSA — INTRADAY 5–15",
        f"{direction_icon} {signal['instrument']} ({signal['symbol']}) — {signal['direction']}",
        f"Qualità tecnica: {signal['score']}/100",
        f"Ingresso trigger: {signal['entry']:.6g}",
        f"Stop Loss: {signal['sl']:.6g}",
        f"Take Profit 1: {signal['tp1']:.6g}",
        f"Take Profit 2: {signal['tp2']:.6g}",
        f"RSI 5m: {signal['rsi']:.1f} · ATR 5m: {signal['atr']:.6g}",
        f"{signal['vwap_label']}: {signal['vwap']:.6g}",
        f"Ultimo prezzo disponibile: {signal['last_price']:.6g}",
        f"Conferma candela 5m: {signal['bar_time']}",
        "Trigger valido solo fino alla chiusura della prossima candela 5m; annullare se non attivato.",
        "Spread: non verificabile sul feed gratuito — controllare bid/ask e costi sul broker.",
        "Segnale indicativo da dati Yahoo; verificare il prezzo CFD/contratto prima di agire.",
        "PAPER ONLY — nessun ordine viene inviato.",
    ])


def scan(now: datetime | None = None, send=False, dry_run=False):
    now = now or datetime.now(timezone.utc)
    found = []
    for name, symbol in INSTRUMENTS.items():
        try:
            found.extend(analyse_instrument(name, symbol, now))
        except Exception as exc:
            logging.warning("[INTRADAY] %s (%s): %s", name, symbol, exc)
    found.sort(key=lambda item: item["score"], reverse=True)
    if dry_run:
        for signal in found[:MAX_DAILY_SIGNALS]:
            print(format_signal(signal))
            print()
        print(f"Strumenti analizzati con setup valido: {len(found)}")
        return found

    selected = reserve_daily_signals(found, now)
    for signal in selected:
        message = format_signal(signal)
        if send:
            delivery = send_telegram(message)
            logging.info("[INTRADAY] %s %s score=%s telegram=%s",
                         signal["instrument"], signal["direction"], signal["score"], delivery)
        else:
            print(message)
    logging.info("[INTRADAY] candidati=%d nuovi_segnali=%d", len(found), len(selected))
    return selected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stella Rossa INTRADAY 5-15, PAPER ONLY")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="analizza senza inviare o salvare segnali")
    mode.add_argument("--send", action="store_true", help="invia i segnali Telegram; nessun ordine")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    scan(send=args.send, dry_run=args.dry_run)
