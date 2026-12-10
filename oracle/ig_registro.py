"""Esporta il registro IG di Stella (JSON Lines) dal database dello stato.

Uso: python -m oracle.ig_registro [percorso_db] > ig_registro.jsonl
Solo lettura del registro: non tocca lo stato né il conto IG.
"""
from __future__ import annotations

import json
import sys

from . import storage

REGISTRY_KEY = "ig:registro"


def export_lines() -> list[str]:
    return [json.dumps(riga, ensure_ascii=False) for riga in (storage.load(REGISTRY_KEY) or [])]


if __name__ == "__main__":
    if len(sys.argv) > 1:
        storage.DB_PATH = sys.argv[1]
    for riga in export_lines():
        print(riga)
