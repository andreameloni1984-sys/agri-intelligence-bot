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


def _esito_scommessa(esiti):
    """Esito di una scommessa su più asset: maggioranza tra i valutati; in parità è incerta."""
    valutati = [e for e in esiti if e in {"CORRETTA", "ERRATA", "INCERTA"}]
    if not valutati:
        return "IN CORSO" if "IN CORSO" in esiti else "SENZA PREZZO"
    giuste, sbagliate = valutati.count("CORRETTA"), valutati.count("ERRATA")
    if giuste != sbagliate:
        return "CORRETTA" if giuste > sbagliate else "ERRATA"
    return "INCERTA"


def _conta(rows, esito_di):
    """Esiti per scommessa: stesso evento, stessa fase e stessa direzione contano una volta sola.
    Gli asset in osservazione restano fuori. None se non c'è nessuna scommessa."""
    from .analysis import OBSERVED
    scommesse = {}
    for r in rows:
        if r["asset"] not in OBSERVED:
            scommesse.setdefault((r["event_id"], r["phase"], r["direction"]), []).append(esito_di(r))
    if not scommesse:
        return None
    esiti = [_esito_scommessa(v) for v in scommesse.values()]
    return {k: esiti.count(k) for k in ("CORRETTA", "ERRATA", "INCERTA", "IN CORSO", "SENZA PREZZO")}


def _conteggio(rows, esito_di):
    c = _conta(rows, esito_di)
    if c is None:
        return None
    return (f"Totale senza osservazione, per scommessa: {c['CORRETTA']} giuste · {c['ERRATA']} sbagliate · "
            f"{c['INCERTA']} incerte" + (f" · {c['IN CORSO']} in corso" if c["IN CORSO"] else "")
            + f" · {c['SENZA PREZZO']} senza prezzo")


def _scommesse_line(entries, now, phase):
    """Direzione per scommessa sugli eventi già conclusi (fase 'published' o 'preliminary')."""
    from .horizon import signal_rows
    from .journal import POST_WINDOW
    chiusi = [e for e in entries if datetime.fromisoformat(e["event_time"]) + POST_WINDOW <= now]
    c = _conta([r for r in signal_rows(chiusi) if r["phase"] == phase], lambda r: r["outcome"])
    giuste, sbagliate, incerte = (c["CORRETTA"], c["ERRATA"], c["INCERTA"]) if c else (0, 0, 0)
    if not giuste + sbagliate + incerte:
        return "nessun segnale valutato"
    pct = 100 * giuste / (giuste + sbagliate) if giuste + sbagliate else None
    return (f"{giuste} giuste · {sbagliate} sbagliate · {incerte} incerte"
            + (f" ({pct:.0f}% delle direzioni nette)".replace(".", ",") if pct is not None else ""))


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
             f"📅 Questa settimana: {w['eventi_conclusi']} dati seguiti, {w['eventi_con_direzione_dopo_dato']} con una direzione dopo il dato, "
             f"{w['eventi_con_previsione_preliminare']} con una previsione",
             f"• Direzione dopo 30-60 minuti (per scommessa): {_scommesse_line(week, now, 'published')}",
             f"• Previsione prima del dato (per scommessa): {_scommesse_line(week, now, 'preliminary')}"]
    lines += ["• " + line for line in _trades_lines(w["dopo_dato"])]
    btc = w["bitcoin_in_osservazione"]
    if btc["valutate"]:
        lines.append(f"• 🪙 Bitcoin in osservazione: {_calls_line(btc)}")
    lines += ["", f"📊 Da quando è attivo: {a['eventi_conclusi']} dati, {a['eventi_con_direzione_dopo_dato']} con direzione dopo il dato, "
              f"{a['eventi_con_previsione_preliminare']} con una previsione",
              f"• Direzione (per scommessa): {_scommesse_line(entries, now, 'published')}",
              f"• Previsione prima del dato (per scommessa): {_scommesse_line(entries, now, 'preliminary')}"]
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
              "Scommessa = stesso evento, stessa fase e stessa direzione: vale una volta sola, con l'esito di maggioranza tra gli asset. "
              "A un mese: chiusura giornaliera del primo giorno utile dopo 30 giorni, rispetto al prezzo del segnale. "
              "Servono almeno 30 segnali per un giudizio affidabile.", "PAPER ONLY"]
    return "\n".join(lines)


def due(now, last_week):
    week_id = f"{now.isocalendar().year}-W{now.isocalendar().week:02d}"
    return (now.weekday() == REPORT_WEEKDAY and now.hour >= REPORT_HOUR_UTC and last_week != week_id), week_id
