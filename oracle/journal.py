"""Forecast journal statistics: `python -m oracle.journal`."""
from datetime import datetime, timezone
import json

from . import storage
from .analysis import OBSERVED
from .main import POST_WINDOW


# Stima dello spread andata e ritorno, in % del prezzo di entrata: ordine di grandezza, da sostituire con lo spread IG reale.
COSTO_RT_PCT = 0.05


def _calls(entries, phase, only=None):
    """only=None: segnali veri (esclusi gli strumenti in osservazione); only="Bitcoin": solo quello."""
    rows, livelli = [], []
    for entry in entries:
        levels = (entry.get(phase, {}).get("levels") or {})
        for asset, row in entry.get(phase, {}).get("evaluation", {}).items():
            if isinstance(row, dict) and ((asset == only) if only else asset not in OBSERVED):
                rows.append(row)
                livelli.append(levels.get(asset) or {})
    outcomes = [row["outcome"] for row in rows]
    correct, wrong = outcomes.count("CORRETTA"), outcomes.count("ERRATA")
    trades = [row["tp_sl"] for row in rows if row.get("tp_sl")]
    # Costo stimato in R per operazione: spread / distanza dello stop. Senza livelli registrati non si stima.
    costi = []
    for row, lv in zip(rows, livelli):
        if row.get("tp_sl") and lv.get("stop_dist") and row["tp_sl"].get("entry"):
            costi.append((row["tp_sl"], COSTO_RT_PCT / 100 * row["tp_sl"]["entry"] / lv["stop_dist"]))
    # Le valutazioni fatte prima della registrazione della fonte non la hanno: si contano a parte, non si indovinano.
    fonti = {}
    for row in rows:
        chiave = row.get("fonte") or "non_registrata"
        fonti[chiave] = fonti.get(chiave, 0) + 1
    return {
        "fonti_prezzi": fonti,
        "con_stop_e_take_profit": {
            "operazioni": len(trades),
            "take_profit": sum(t["exit"] == "TP" for t in trades),
            "stop_loss": sum(t["exit"] == "SL" for t in trades),
            "chiuse_a_60_minuti": sum(t["exit"] == "60 MIN" for t in trades),
            "risultato_totale_R": round(sum(t["r"] for t in trades), 2),
            "risultato_totale_eur": round(sum(t.get("eur", 0) for t in trades), 2),
            "operazioni_con_costo": len(costi),
            "risultato_netto_stimato_R": round(sum(t["r"] - c for t, c in costi), 2),
        },
        "valutate": len(outcomes), "corrette": correct, "errate": wrong,
        "incerte": outcomes.count("INCERTA"), "prezzi_mancanti": outcomes.count("PREZZI MANCANTI"),
        "direzioni_corrette_pct": round(100 * correct / (correct + wrong), 1) if correct + wrong else None,
    }


def stats(entries, now=None):
    now = now or datetime.now(timezone.utc)
    closed = [entry for entry in entries if datetime.fromisoformat(entry["event_time"]) + POST_WINDOW <= now]
    published = [entry for entry in closed if "published" in entry]
    directional = [entry for entry in published
                   if any(value in {"LONG", "SHORT"} for value in entry["published"]["directions"].values())]
    previews = [entry for entry in closed
                if any(value in {"LONG", "SHORT"} for value in entry.get("preliminary", {}).get("directions", {}).values())]
    delays = [entry["published"]["delay_s"] for entry in published
              if entry["published"]["delivery"] in {"delivered", "unknown", "dry_run"}]
    return {
        "eventi_conclusi": len(closed),
        "copertura_dato_pubblicato_pct": round(100 * len(published) / len(closed), 1) if closed else None,
        "eventi_con_direzione_dopo_dato": len(directional),
        "eventi_con_previsione_preliminare": len(previews),
        "ritardo_medio_notifica_s": round(sum(delays) / len(delays), 1) if delays else None,
        "dopo_dato": _calls(closed, "published"),
        "previsione_preliminare": _calls(closed, "preliminary"),
        "bitcoin_in_osservazione": _calls(closed, "published", only="Bitcoin"),
    }


if __name__ == "__main__":
    print(json.dumps(stats(storage.journal_entries()), indent=2, ensure_ascii=False))
