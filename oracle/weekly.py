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


def _trades_lines(c):
    from .journal import COSTO_RT_PCT
    t = c["con_stop_e_take_profit"]
    if not t["operazioni"]:
        return []
    lines = [f"Uscite simulate: {t['operazioni']} · ✅ {t['take_profit']} take profit · "
             f"❌ {t['stop_loss']} stop · ⏱️ {t['chiuse_a_60_minuti']} chiuse a 60 min (non sono take profit)",
             f"Risultato lordo: {t['risultato_totale_R']:+.1f}R".replace(".", ",")
             + (f" ({_eur(t['risultato_totale_eur'])})" if t["risultato_totale_eur"] else "")]
    if t["operazioni_con_costo"]:
        lines.append((f"Dopo costo stimato {COSTO_RT_PCT:g}% a operazione (su {t['operazioni_con_costo']} con dati completi): "
                      f"{t['risultato_netto_stimato_R']:+.1f}R").replace(".", ","))
    return lines


ESITO_TESTO = {"CORRETTA": "✅ giusta", "ERRATA": "❌ sbagliata", "INCERTA": "➖ incerta",
               "PREZZI MANCANTI": "⚠️ senza prezzi", "SENZA PREZZO": "⚠️ senza prezzo"}
MAX_RIGHE = 20


def _fase(phase):
    return "previsione" if phase == "preliminary" else "dopo il dato"


def _riga(r, esito_key, dopo=None):
    from .analysis import OBSERVED
    from .horizon import event_label
    tag = " (osservazione)" if r["asset"] in OBSERVED else ""
    esito = ESITO_TESTO.get(esito_key, "⏳ in corso")
    riga = f"• {event_label(r['event_id'], r['when'])} · {_fase(r['phase'])} · {r['asset']} {r['direction']}{tag} → {esito}"
    if dopo is not None:
        riga += f" · giorno dopo {ESITO_TESTO.get(dopo, '⏳ in corso')}"
    return riga


def _conteggio(rows, esito_di):
    from .analysis import OBSERVED
    esiti = [esito_di(r) for r in rows if r["asset"] not in OBSERVED]
    if not esiti:
        return None
    giuste, sbagliate, incerte = esiti.count("CORRETTA"), esiti.count("ERRATA"), esiti.count("INCERTA")
    return (f"Totale senza osservazione: {giuste} giuste · {sbagliate} sbagliate · {incerte} incerte · "
            f"{len(esiti) - giuste - sbagliate - incerte} senza prezzo")


def _sezione(rows, esito_di, vuoto, dopo_di=None):
    if not rows:
        return [vuoto]
    out = [_riga(r, esito_di(r), dopo_di(r) if dopo_di else None) for r in rows[:MAX_RIGHE]]
    if len(rows) > MAX_RIGHE:
        out.append(f"… altri {len(rows) - MAX_RIGHE} nel diario")
    conteggio = _conteggio(rows, esito_di)
    if conteggio:
        out.append(conteggio)
    return out


def message(entries, now, fetch=None):
    from .horizon import daily_closes, one_month_rows, week_rows
    from .journal import stats
    fetch = fetch or daily_closes
    week = [e for e in entries if now - datetime.fromisoformat(e["event_time"]) <= timedelta(days=7)]
    w, a = stats(week, now), stats(entries, now)
    lines = ["☭ КРАСНАЯ ЗВЕЗДА ★ — pagellino dati USA", "",
             f"📅 Questa settimana: {w['eventi_conclusi']} dati seguiti, {w['eventi_con_direzione_dopo_dato']} con una direzione",
             f"• Direzione dopo 30-60 minuti: {_calls_line(w['dopo_dato'])}"]
    lines += ["• " + line for line in _trades_lines(w["dopo_dato"])]
    btc = w["bitcoin_in_osservazione"]
    if btc["valutate"]:
        lines.append(f"• 🪙 Bitcoin in osservazione: {_calls_line(btc)}")
    lines += ["", f"📊 Da quando è attivo: {a['eventi_conclusi']} dati, {a['eventi_con_direzione_dopo_dato']} con direzione",
              f"• Direzione: {_calls_line(a['dopo_dato'])}"]
    lines += ["• " + line for line in _trades_lines(a["dopo_dato"])]
    if a["bitcoin_in_osservazione"]["valutate"]:
        lines.append(f"• 🪙 Bitcoin in osservazione: {_calls_line(a['bitcoin_in_osservazione'])}")
    settimana = sorted(week_rows(entries, now, fetch=fetch), key=lambda r: (r["when"], r["phase"]))
    maturi = sorted(one_month_rows(entries, now, fetch=fetch), key=lambda r: (r["when"], r["phase"]))
    lines += ["", "🧾 Segnali della settimana (esito a 60 minuti e giorno dopo):"]
    lines += _sezione(settimana, lambda r: r["outcome"], "nessun segnale con direzione questa settimana",
                      dopo_di=lambda r: r["giorno_dopo"]["outcome"])
    lines += ["", "🧾 Segnali di un mese fa (esito a un mese):"]
    lines += _sezione(maturi, lambda r: r["mese"]["outcome"], "nessun segnale maturo questa settimana")
    lines += ["", "«Giusta» = prezzo dalla parte indicata sia dopo 30 sia dopo 60 minuti. "
              "Giorno dopo: chiusura del giorno di borsa successivo, se già conclusa. "
              "A un mese: chiusura giornaliera del primo giorno utile dopo 30 giorni, rispetto al prezzo del segnale. "
              "Servono almeno 30 segnali per un giudizio affidabile.", "PAPER ONLY"]
    return "\n".join(lines)


def due(now, last_week):
    week_id = f"{now.isocalendar().year}-W{now.isocalendar().week:02d}"
    return (now.weekday() == REPORT_WEEKDAY and now.hour >= REPORT_HOUR_UTC and last_week != week_id), week_id
