"""Pagellino settimanale di Stella Rossa su Telegram (venerdì sera, dopo l'ultimo dato della settimana)."""
from datetime import datetime, timedelta, timezone

REPORT_WEEKDAY, REPORT_HOUR_UTC = 4, 20     # venerdì dalle 21:00 italiane (22:00 con l'ora legale)


def _eur(x):
    return f"{x:+.2f} €".replace(".", ",")


def _calls_line(c):
    if not c["valutate"]:
        return "nessun segnale valutato"
    pct = c["direzioni_corrette_pct"]
    return (f"{c['corrette']} giuste · {c['errate']} sbagliate · {c['incerte']} incerte"
            + (f" ({pct:.0f}% delle direzioni nette)".replace(".", ",") if pct is not None else ""))


def _trades_line(c):
    t = c["con_stop_e_take_profit"]
    if not t["operazioni"]:
        return None
    return (f"Con stop e take profit: {t['operazioni']} operazioni · ✅ {t['take_profit']} take profit · "
            f"❌ {t['stop_loss']} stop · ⏱️ {t['chiuse_a_60_minuti']} chiuse a 60 min · "
            f"totale {t['risultato_totale_R']:+.1f}R".replace(".", ",")
            + (f" ({_eur(t['risultato_totale_eur'])})" if t["risultato_totale_eur"] else ""))


def message(entries, now):
    from .journal import stats
    week = [e for e in entries if now - datetime.fromisoformat(e["event_time"]) <= timedelta(days=7)]
    w, a = stats(week, now), stats(entries, now)
    lines = ["☭ КРАСНАЯ ЗВЕЗДА ★ — pagellino dati USA", "",
             f"📅 Questa settimana: {w['eventi_conclusi']} dati seguiti, {w['eventi_con_direzione_dopo_dato']} con una direzione",
             f"• Direzione dopo 30-60 minuti: {_calls_line(w['dopo_dato'])}"]
    tl = _trades_line(w["dopo_dato"])
    if tl:
        lines.append("• " + tl)
    btc = w["bitcoin_in_osservazione"]
    if btc["valutate"]:
        lines.append(f"• 🪙 Bitcoin in osservazione: {_calls_line(btc)}")
    lines += ["", f"📊 Da quando è attivo: {a['eventi_conclusi']} dati, {a['eventi_con_direzione_dopo_dato']} con direzione",
              f"• Direzione: {_calls_line(a['dopo_dato'])}"]
    tl = _trades_line(a["dopo_dato"])
    if tl:
        lines.append("• " + tl)
    if a["bitcoin_in_osservazione"]["valutate"]:
        lines.append(f"• 🪙 Bitcoin in osservazione: {_calls_line(a['bitcoin_in_osservazione'])}")
    lines += ["", "«Giusta» = prezzo dalla parte indicata sia dopo 30 sia dopo 60 minuti. "
              "Servono almeno 30 segnali per un giudizio affidabile.", "PAPER ONLY"]
    return "\n".join(lines)


def due(now, last_week):
    week_id = f"{now.isocalendar().year}-W{now.isocalendar().week:02d}"
    return (now.weekday() == REPORT_WEEKDAY and now.hour >= REPORT_HOUR_UTC and last_week != week_id), week_id
