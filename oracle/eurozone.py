"""Anteprima dell'inflazione flash dell'area euro: nessun segnale direzionale.

Prima dell'uscita il messaggio mostra solo consenso e precedente, presi dal feed
ForexFactory (copre la settimana in corso). L'esito non è ancora collegato: la fonte
ufficiale (Eurostat) non è raggiungibile dall'ambiente di sviluppo e va verificata
dall'ambiente di produzione prima di usarla.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")
HEADER = "☭ КРАСНАЯ ЗВЕЗДА ★ — 🔬 OSSERVAZIONE AREA EURO"
FLASH_TITLES = {
    "CPI Flash Estimate y/y": "Inflazione area euro (flash)",
    "Core CPI Flash Estimate y/y": "Inflazione core area euro (flash)",
}


def is_flash(row):
    return row.get("country") == "EUR" and row.get("title") in FLASH_TITLES


def previews(rows):
    """Uscite flash dell'area euro della settimana, una per istante e titolo."""
    found = {}
    for row in rows:
        if not is_flash(row):
            continue
        try:
            stamp = datetime.fromisoformat(row["date"]).astimezone(timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        key = f"eu:{stamp:%Y%m%dT%H%M}:{row['title']}"
        found.setdefault(key, {"id": key, "stamp": stamp.isoformat(), "title": FLASH_TITLES[row["title"]],
                               "forecast": row.get("forecast") or "", "previous": row.get("previous") or ""})
    return list(found.values())


def _when(item):
    return datetime.fromisoformat(item["stamp"]).astimezone(ROME).strftime("%d/%m %H:%M")


def _value(text):
    return text.replace(".", ",")


def preview_text(item):
    lines = [f"{HEADER} (nessun segnale)", "", f"📅 {item['title']} · {_when(item)}"]
    if item["forecast"]:
        lines.append(f"Consenso: {_value(item['forecast'])}")
    if item["previous"]:
        lines.append(f"Precedente: {_value(item['previous'])}")
    lines.append("Solo misurazione: nessuna indicazione di direzione.")
    return "\n".join(lines)
