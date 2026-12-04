"""Osservazione delle decisioni BCE sui tassi: nessun segnale direzionale.

I messaggi non dicono di comprare o vendere: servono a misurare nel tempo come escono le
decisioni rispetto al tasso precedente.

* Date e titolo: feed ForexFactory (copre solo la settimana in corso).
* Esito: serie FRED ECBMRRFR (tasso di rifinanziamento principale). FRED riporta il cambio
  alla data di efficacia, circa sei giorni dopo la decisione, quindi l'esito si legge solo
  dopo quella data.

Il sito della BCE non è raggiungibile dall'ambiente di sviluppo: il dato non è confrontato
con la BCE.
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import net

ROME = ZoneInfo("Europe/Rome")
FRED_RATE = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=ECBMRRFR"
FRED_SOURCE = "https://fred.stlouisfed.org/series/ECBMRRFR"
EFFECT_DAYS = 7                   # FRED: il cambio compare alla data di efficacia (circa +6 giorni)
WAIT_LIMIT = timedelta(days=10)   # oltre questo termine si avvisa che l'esito non è stato letto
HEADER = "☭ КРАСНАЯ ЗВЕЗДА ★ — 🔬 OSSERVAZIONE BCE"


def is_ecb_rate(row):
    """Riga ForexFactory della decisione sui tassi (non conferenze, dichiarazioni o indicatori)."""
    title = row.get("title") or ""
    return row.get("country") == "EUR" and ("Refinancing Rate" in title or ("ECB" in title and "Rate" in title))


def decisions(rows):
    """Decisioni BCE trovate nelle righe, una per istante (ForexFactory può ripetere la stessa riunione)."""
    found = {}
    for row in rows:
        if not is_ecb_rate(row):
            continue
        try:
            stamp = datetime.fromisoformat(row["date"]).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        key = f"ecb:{stamp:%Y%m%dT%H%M}"
        found.setdefault(key, {"id": key, "stamp": stamp.isoformat(),
                               "title": row.get("title", ""), "forecast": row.get("forecast") or ""})
    return list(found.values())


def fetch_series():
    """Serie FRED ECBMRRFR come [(data, valore)] in ordine di data, senza i buchi."""
    series = []
    for line in net.get(FRED_RATE, timeout=15).text.splitlines()[1:]:
        stamp, _, value = line.partition(",")
        if value.strip() not in ("", "."):
            series.append((date.fromisoformat(stamp), float(value)))
    return series


def outcome(series, decision_day):
    """Esito della decisione, solo quando la serie copre già la data di efficacia; altrimenti None."""
    if not series or series[-1][0] < decision_day + timedelta(days=EFFECT_DAYS):
        return None
    before = [value for day, value in series if day < decision_day]
    if not before:
        return None
    previous, current = before[-1], series[-1][1]
    return {"previous": previous, "current": current, "change_bp": round((current - previous) * 100)}


def _pct(value):
    return f"{value:.2f}%".replace(".", ",")


def _when(item):
    return datetime.fromisoformat(item["stamp"]).astimezone(ROME).strftime("%d/%m %H:%M")


def preliminary_text(item, series):
    rate = _pct(series[-1][1]) if series else "non disponibile"
    lines = [f"{HEADER} (nessun segnale)", "", f"📅 {item['title']} · {_when(item)}",
             f"Tasso di riferimento ora: {rate}"]
    if item.get("forecast"):
        lines.append(f"Consenso: {item['forecast']}")
    lines.append("Solo misurazione: nessuna indicazione di direzione.")
    return "\n".join(lines)


def published_text(item, result):
    change = result["change_bp"]
    verdict = "invariato" if change == 0 else f"{'rialzo' if change > 0 else 'taglio'} di {abs(change)} punti base"
    return "\n".join([f"{HEADER}: esito", "", f"📅 {item['title']} · {_when(item)}",
                      f"Tasso: {_pct(result['previous'])} → {_pct(result['current'])}",
                      f"Esito: {verdict}",
                      "Fonte: FRED, serie ECBMRRFR (dati BCE, data di efficacia). Nessun segnale."])


def late_text(item):
    return "\n".join([f"{HEADER}: esito non letto", "", f"📅 {item['title']} · {_when(item)}",
                      f"Nessun esito sulla serie FRED entro {WAIT_LIMIT.days} giorni. "
                      "Controlla la BCE. Nessun segnale."])
