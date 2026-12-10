"""Calendar-first scheduler.

Each call to main() does only the work that is due and returns the seconds until
the next useful check. Outside event windows nothing is fetched except the
cached official calendar.

Per event:
  * T-30 min: one preliminary message (direction or "previsione non disponibile").
  * From T: poll the issuing agency (15 s, then 30 s, then 2 min) until the figure
    is out, send one "dato pubblicato" message and stop.
  * T+60 min after each signal with stop/take profit: reminder to close what is still open.
  * T+61 min after each signal: record futures prices for the journal.
  * Tassi BCE (solo osservazione, nessun segnale): preavviso a T-30 min, poi esito quando
    la serie FRED riporta la data di efficacia (vedi oracle/ecb.py).
"""
from dataclasses import asdict, fields
from datetime import datetime, timedelta, timezone
import argparse
import hashlib
import json
import logging
import time

from . import ecb, eurozone, storage
from .analysis import UNKNOWN, interpret
from .calendar import fetch_economic_calendar
from .consensus import forexfactory_week
from .models import EVENTS, Context, Release, event_kind
from .news import fetch_context
from .levels import plan as plan_levels
from .analysis import OBSERVED, observations
from .notify import format_message, send_telegram
from .prices import HORIZONS, evaluate
from . import ig_trade
from .releases import fetch_release

PRE_WINDOW = timedelta(minutes=30)
POST_WINDOW = timedelta(hours=2)
# Yahoo pubblica i prezzi dei future con circa 10-15 minuti di ritardo: si valuta dopo 75 minuti
# e, se qualche prezzo manca ancora, si riprova ogni 30 minuti per qualche ora.
PRICE_DELAY = timedelta(minutes=max(HORIZONS) + 15)
PRICE_RETRY = timedelta(minutes=30)
PRICE_RETRY_LIMIT = timedelta(hours=6)
PRICE_EXPIRY = timedelta(days=6)  # Yahoo keeps 1-minute bars for about a week
STAY_ALIVE = timedelta(minutes=45)
REMINDER_AFTER = timedelta(minutes=60)
REMINDER_EXPIRY = timedelta(hours=3)   # dopo 3 ore il promemoria non serve più
LATE_CHECK_LIMIT = timedelta(hours=1)  # avviso di mancata lettura: solo nell'ora dopo la fine della finestra
ECB_RECHECK = timedelta(hours=6)       # esito BCE: FRED cambia alla data di efficacia, non serve controllare di più


def _calendar(now):
    cache = storage.load("official_calendar", {})
    events = cache.get("events", [])
    refresh = datetime.fromisoformat(cache["refresh"]) if "refresh" in cache else now
    if now < refresh:
        logging.info("[CALENDAR] cache_hit events=%d next_refresh=%s", len(events), refresh.isoformat())
        return events, refresh
    fresh = fetch_economic_calendar(now=now)
    # Keep events of a temporarily unavailable source, replace those of sources that answered.
    sources = {item["source"] for item in fresh}
    events = fresh + [item for item in events if item["source"] not in sources
                      and datetime.fromisoformat(item["date_utc"]) >= now - POST_WINDOW]
    refresh = now + timedelta(hours=6 if len(sources) >= 6 else 1)
    storage.save("official_calendar", {"events": events, "refresh": refresh.isoformat()})
    logging.info("[CALENDAR] refreshed events=%d sources=%s next_refresh=%s",
                 len(events), ",".join(sorted(sources)) or "none", refresh.isoformat())
    return events, refresh


def _context(event, now):
    """Fetch consensus/estimate once per phase and reuse it (no repeated requests)."""
    key = f"context:{event['id']}"
    phase = "preliminary" if now < datetime.fromisoformat(event["date_utc"]) else "published"
    saved = storage.load(key, {})
    names = {item.name for item in fields(Context)}
    if saved.get("_phase") in {phase, "preliminary"} and (saved.get("consensus") or phase == "preliminary"):
        return Context(**{name: value for name, value in saved.items() if name in names})
    context = fetch_context(event, now)
    storage.save(key, {**asdict(context), "_phase": phase})
    return context


def _poll_delay(now, stamp):
    late = now - stamp
    return timedelta(seconds=15 if late < timedelta(minutes=5) else 30 if late < timedelta(minutes=20) else 120)


# "unknown" (timeout dopo l'invio) NON si ripete: il messaggio potrebbe essere già arrivato.
DEFINITE_FAILURES = ("rejected", "unconfigured")
DELIVERY_RETRY_WINDOW = timedelta(minutes=45)


def _deliver(event, phase, message, payload, now, dry_run):
    if dry_run:
        logging.info("[DRY-RUN]\n%s", message)
        return "dry_run"
    fingerprint = hashlib.sha256(f"{event['id']}:{phase}".encode()).hexdigest()
    if not storage.record(event["id"], phase, fingerprint, now, payload):
        return "duplicate"
    result = send_telegram(message)
    if result in DEFINITE_FAILURES:
        # Messaggio sicuramente NON consegnato (Telegram l'ha rifiutato o mancano i segreti):
        # si riprova per un po', così un problema risolto in fretta non fa perdere il segnale.
        first_key = f"first_failure:{event['id']}:{phase}"
        first = storage.load(first_key)
        if first is None:
            storage.save(first_key, now.isoformat())
            first = now.isoformat()
        if now - datetime.fromisoformat(first) < DELIVERY_RETRY_WINDOW:
            logging.warning("[TELEGRAM] %s for %s/%s: retrying", result, event["id"], phase)
            result = "retry"
    storage.finish(event["id"], phase, fingerprint, result)
    return result


def _alert_if_unread(event, now, dry_run):
    """Un solo avviso alla fine della finestra se il dato non è mai stato letto: meglio un messaggio che un silenzio."""
    key = f"late:{event['id']}"
    if dry_run or storage.load(key):
        return
    _, delivery = storage.last_result(event["id"], "published")
    if delivery == "delivered":
        return
    storage.save(key, now.isoformat())
    send_telegram(f"⚠️ {event['event']}: dato non letto entro 2 ore dall'uscita. "
                  "Nessun segnale da questa uscita: controlla la fonte ufficiale.")


def _process(event, stamp, now, dry_run):
    """Handle the current phase of one event; return when it needs another look (or None)."""
    event_id = event["id"]
    kind = event_kind(event["event"])
    preliminary = now < stamp
    phase = "preliminary" if preliminary else "published"
    done_key = f"done:{event_id}:{phase}"
    if storage.load(done_key):
        return None
    storage.journal_update(event_id, event["date_utc"], event=event["event"], label=EVENTS[kind][1],
                           source=event["url"], note=event.get("note", ""))

    context = _context(event, now)
    release = None if preliminary else fetch_release(event)
    if not preliminary and (release is None or not release.actual):
        logging.info("[EVENT] id=%s waiting_for_release", event_id)
        return now + _poll_delay(now, stamp)

    release = release or Release({}, event["url"])
    analysis = interpret(kind, release, context, preliminary)
    source = " | ".join(dict.fromkeys([event["url"], *context.urls])) if preliminary else release.url
    payload = {"release": asdict(release), "context": asdict(context), "analysis": asdict(analysis)}
    levels = plan_levels(analysis.directions) if not dry_run else {}
    observed = observations(kind, analysis)
    message = format_message(event, analysis, source, preliminary, levels=levels, observed=observed)
    delivery = _deliver(event, phase, message, payload, now, dry_run)
    logging.info("[EVENT] id=%s phase=%s directions=%s telegram=%s", event_id, phase,
                 json.dumps(analysis.directions, sort_keys=True), delivery)
    if delivery == "retry":
        return now + timedelta(seconds=30)
    storage.save(done_key, True)
    storage.journal_update(event_id, event["date_utc"], **{phase: {
        "sent_at": now.isoformat(), "delivery": delivery, "delay_s": round((now - stamp).total_seconds()),
        "directions": analysis.directions, "reason": analysis.reason, "source": source, "levels": levels, "observed": observed,
        "data": {"actual": release.actual, "previous": {**context.previous, **release.previous},
                 "revised": release.revised, "consensus": context.consensus,
                 "scenario": context.scenario, "scenario_source": context.scenario_source},
    }})
    if phase == "published" and not dry_run:
        try:
            ig_trade.on_signal(event_id, analysis.directions, levels, now)
        except Exception:
            logging.exception("[IG] signal error id=%s", event_id)
    return None


def _evaluate_prices(now):
    next_due = None
    for entry in storage.journal_entries():
        for phase in ("preliminary", "published"):
            item = entry.get(phase)
            if not item or "evaluation" in item:
                continue
            if not any(direction != UNKNOWN for direction in item["directions"].values()):
                continue
            sent = datetime.fromisoformat(item["sent_at"])
            if now < sent + PRICE_DELAY:
                next_due = min(filter(None, (next_due, sent + PRICE_DELAY)))
                continue
            evaluation = (evaluate({**item["directions"], **item.get("observed", {})}, sent, item.get("levels"))
                          if now - sent < PRICE_EXPIRY
                          else {"error": "prezzi a 1 minuto non più disponibili"})
            # Gli strumenti in osservazione (Bitcoin) non fanno ritardare la registrazione dei segnali veri.
            missing = any(isinstance(row, dict) and row.get("outcome") == "PREZZI MANCANTI"
                          for asset, row in evaluation.items() if asset not in OBSERVED)
            if missing and now - sent < PRICE_RETRY_LIMIT:
                logging.info("[JOURNAL] id=%s phase=%s prezzi ancora mancanti: riprovo", entry["event_id"], phase)
                next_due = min(filter(None, (next_due, now + PRICE_RETRY)))
                continue
            item["evaluation"] = evaluation
            storage.journal_update(entry["event_id"], entry["event_time"], **{phase: item})
            logging.info("[JOURNAL] id=%s phase=%s evaluation=%s", entry["event_id"], phase,
                         json.dumps(item["evaluation"], sort_keys=True))
    return next_due


def _fred_series():
    try:
        return ecb.fetch_series()
    except Exception as exc:
        logging.warning("[ECB] fred error=%s", type(exc).__name__)
        return None


def _week_rows(now, dry_run):
    """Feed ForexFactory della settimana, letto una sola volta a settimana (BCE e area euro)."""
    year, number, _ = now.isocalendar()
    marker = f"{year}-W{number:02d}"
    if storage.load("ff_week_read") == marker:
        return []
    rows = forexfactory_week(now)
    if not dry_run:
        storage.save("ff_week_read", marker)
    return rows


def _ecb_observation(now, dry_run, week=None):
    """Osservazione senza segnale delle decisioni BCE sui tassi; restituisce il prossimo controllo.

    Il feed ForexFactory copre solo la settimana in corso: le decisioni viste restano nello
    storage finché l'esito è letto o il termine è scaduto.
    """
    pending = storage.load("ecb_pending", {})
    for item in ecb.decisions(_week_rows(now, dry_run) if week is None else week):
        pending.setdefault(item["id"], item)
    series = None
    next_due = None
    for key, item in list(pending.items()):
        stamp = datetime.fromisoformat(item["stamp"])
        if now >= stamp + ecb.WAIT_LIMIT + LATE_CHECK_LIMIT:
            del pending[key]
            continue
        if now < stamp - PRE_WINDOW:
            next_due = min(filter(None, (next_due, stamp - PRE_WINDOW)))
            continue
        if series is None:
            series = _fred_series()
        event = {"id": key}
        if now < stamp:
            delivery = _deliver(event, "preliminary", ecb.preliminary_text(item, series), item, now, dry_run)
            wake = now + timedelta(seconds=30) if delivery == "retry" else stamp
            next_due = min(filter(None, (next_due, wake)))
            continue
        result = ecb.outcome(series, stamp.astimezone(ecb.ROME).date()) if series else None
        if result is None and now < stamp + ecb.WAIT_LIMIT:
            next_due = min(filter(None, (next_due, now + ECB_RECHECK)))
            continue
        phase = "published" if result else "late"
        text = ecb.published_text(item, result) if result else ecb.late_text(item)
        delivery = _deliver(event, phase, text, {**item, "outcome": result}, now, dry_run)
        logging.info("[ECB] id=%s phase=%s telegram=%s", key, phase, delivery)
        if delivery == "retry":
            next_due = min(filter(None, (next_due, now + timedelta(seconds=30))))
            continue
        del pending[key]
    if not dry_run:
        storage.save("ecb_pending", pending)
    return next_due


def _eurozone_preview(now, dry_run, week=None):
    """Anteprima (consenso e precedente) dell'inflazione flash dell'area euro; restituisce il prossimo controllo."""
    pending = storage.load("eu_pending", {})
    for item in eurozone.previews(_week_rows(now, dry_run) if week is None else week):
        pending.setdefault(item["id"], item)
    next_due = None
    for key, item in list(pending.items()):
        stamp = datetime.fromisoformat(item["stamp"])
        if now >= stamp:
            del pending[key]
            continue
        if now < stamp - PRE_WINDOW:
            next_due = min(filter(None, (next_due, stamp - PRE_WINDOW)))
            continue
        delivery = _deliver({"id": key}, "preview", eurozone.preview_text(item), item, now, dry_run)
        logging.info("[EU] id=%s telegram=%s", key, delivery)
        wake = now + timedelta(seconds=30) if delivery == "retry" else stamp
        next_due = min(filter(None, (next_due, wake)))
    if not dry_run:
        storage.save("eu_pending", pending)
    return next_due


def close_reminder_text(item, label):
    trades = [f"{asset.upper()} {direction}" for asset, direction in item["directions"].items()
              if direction in ("LONG", "SHORT") and asset in (item.get("levels") or {})]
    if not trades:
        return None
    return "\n".join([
        "☭ КРАСНАЯ ЗВЕЗДА ★ — ⏰ SONO PASSATI 60 MINUTI",
        "",
        f"📅 {label}",
        f"Chiudi adesso se è ancora aperta: {', '.join(trades)}",
        "(se ha già preso stop o take profit, non devi fare niente)",
    ])


def _close_reminders(now, dry_run):
    """Promemoria di chiusura 60 minuti dopo ogni segnale con stop e take profit; restituisce il prossimo."""
    next_due = None
    for entry in storage.journal_entries():
        for phase in ("preliminary", "published"):
            item = entry.get(phase)
            if not item or item.get("close_reminder") or item.get("delivery") != "delivered":
                continue
            text = close_reminder_text(item, entry.get("label", entry.get("event", "")))
            if text is None:
                continue
            due = datetime.fromisoformat(item["sent_at"]) + REMINDER_AFTER
            if now >= due + REMINDER_EXPIRY:
                continue
            if now < due:
                next_due = min(filter(None, (next_due, due)))
                continue
            if dry_run:
                print(text)
                result = "dry-run"
            else:
                result = send_telegram(text)
                if result in ("rejected", "retry"):
                    next_due = min(filter(None, (next_due, now + timedelta(minutes=2))))
                    continue
            item["close_reminder"] = result
            storage.journal_update(entry["event_id"], entry["event_time"], **{phase: item})
            logging.info("[REMINDER] id=%s phase=%s result=%s", entry["event_id"], phase, result)
    return next_due


def _weekly_report(now, dry_run):
    from . import weekly
    is_due, week_id = weekly.due(now, storage.load("weekly_report_week"))
    if not is_due:
        return
    text = weekly.message(storage.journal_entries(), now)
    if dry_run:
        print(text)
        return
    if send_telegram(text) in ("delivered", "rejected", "unknown"):
        storage.save("weekly_report_week", week_id)


def main(now=None, dry_run=False):
    now = now or datetime.now(timezone.utc)
    if not dry_run:
        try:
            ig_trade.maintain(now)
        except Exception:
            logging.exception("[IG] maintain error")
    events, next_check = _calendar(now)
    active = 0
    for event in events:
        if not event_kind(event["event"]):
            continue
        stamp = datetime.fromisoformat(event["date_utc"])
        if now < stamp - PRE_WINDOW:
            next_check = min(next_check, stamp - PRE_WINDOW)
        elif now < stamp + POST_WINDOW:
            active += 1
            try:
                due = _process(event, stamp, now, dry_run)
            except Exception:
                logging.exception("[EVENT] id=%s error", event["id"])
                due = now + timedelta(seconds=30)
            if due is None and now < stamp:
                due = stamp  # preliminary done: next look at publication time
            if due is not None:
                next_check = min(next_check, due)
        elif now < stamp + POST_WINDOW + LATE_CHECK_LIMIT:
            _alert_if_unread(event, now, dry_run)
    try:
        week = _week_rows(now, dry_run)
    except Exception:
        logging.exception("[FF] week read error")
        week = []
    try:
        ecb_due = _ecb_observation(now, dry_run, week)
    except Exception:
        logging.exception("[ECB] observation error")
        ecb_due = None
    try:
        eu_due = _eurozone_preview(now, dry_run, week)
    except Exception:
        logging.exception("[EU] preview error")
        eu_due = None
    for due in (ecb_due, eu_due):
        if due:
            next_check = min(next_check, due)
    try:
        reminder_due = _close_reminders(now, dry_run)
    except Exception:
        logging.exception("[REMINDER] error")
        reminder_due = None
    if reminder_due:
        next_check = min(next_check, reminder_due)
    try:
        price_due = _evaluate_prices(now)
    except Exception:
        logging.exception("[JOURNAL] price evaluation error")
        price_due = None
    if price_due:
        next_check = min(next_check, price_due)
    try:
        _weekly_report(now, dry_run)
    except Exception:
        logging.exception("[WEEKLY] report error")
    logging.info("[DONE] calendar_events=%d active_windows=%d next_check=%s",
                 len(events), active, next_check.isoformat())
    return max(1, (next_check - now).total_seconds())


def run(loop_minutes=0, dry_run=False, clock=lambda: datetime.now(timezone.utc), sleep=time.sleep):
    """One pass, or (GitHub Actions) stay alive while the next check is close.

    A scheduled run that starts up to 45 minutes before a check waits for it, so
    publication is followed within seconds even when cron starts late or irregularly.
    """
    deadline = clock() + timedelta(minutes=loop_minutes)
    while True:
        delay = main(now=clock(), dry_run=dry_run)
        wake = clock() + timedelta(seconds=delay)
        if not loop_minutes or wake > deadline or timedelta(seconds=delay) > STAY_ALIVE:
            return
        logging.info("[LOOP] sleeping %.0fs", delay)
        sleep(delay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--loop-minutes", type=int, default=0,
                        help="keep running while the next check is within 45 minutes (max N minutes)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(args.loop_minutes, args.dry_run)
