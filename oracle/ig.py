"""Client IG REST per il conto DEMO di Stella Rossa.

Il client rifiuta qualunque ambiente diverso da demo. Le funzioni di scrittura sono
solo per aprire e chiudere posizioni su quel conto; nessuna chiamata a conti live.

Attivazione: IG_TRADING=on, IG_ENV=demo e i secret IG_API_KEY, IG_USERNAME, IG_PASSWORD.
Senza uno di questi, il bot non apre nulla. Nessun valore di credenziale viene stampato.

Riferimenti IG (labs, versioni verificate): POST /positions/otc v2, DELETE /positions/otc v1,
GET /confirms/{dealReference} v1, GET /positions v2, GET /markets/{epic} v3,
GET /history/transactions v2.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Mapping

import requests

DEMO_BASE = "https://demo-api.ig.com/gateway/deal"
REQUIRED_SECRETS = ("IG_API_KEY", "IG_USERNAME", "IG_PASSWORD")
TIMEOUT = 20


def numero(valore):
    """IG restituisce spesso i numeri come stringhe ("1", "5.0"): qui diventano float, altrimenti None.

    Senza questa conversione una moltiplicazione prezzo * valueOfOnePip solleva TypeError e
    nessun ordine viene inviato (è successo il 17 dicembre 2026 su un segnale dell'oro).
    """
    if valore is None or isinstance(valore, bool):
        return None
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


class IGError(RuntimeError):
    """Risposta IG non valida o configurazione non ammessa. Il messaggio non contiene credenziali."""


def config(env: Mapping[str, str] | None = None) -> dict | None:
    """Configurazione del conto demo, oppure None se il trading IG è spento o incompleto."""
    env = os.environ if env is None else env
    if (env.get("IG_TRADING") or "").strip().lower() != "on":
        return None
    ig_env = (env.get("IG_ENV") or "demo").strip().lower()
    if ig_env != "demo":
        raise IGError("IG_ENV deve essere 'demo': il bot non opera sul conto live")
    missing = [name for name in REQUIRED_SECRETS if not (env.get(name) or "").strip()]
    if missing:
        logging.warning("[IG] trading spento: secret mancanti (%s)", ", ".join(missing))
        return None
    return {
        "base": DEMO_BASE,
        "api_key": env["IG_API_KEY"].strip(),
        "username": env["IG_USERNAME"].strip(),
        "password": env["IG_PASSWORD"],
    }


def _code(resp) -> str:
    try:
        value = resp.json().get("errorCode")
    except Exception:  # risposta senza JSON
        return ""
    return f" ({value})" if isinstance(value, str) and value else ""


class IGClient:
    def __init__(self, cfg: dict, http=None):
        self._cfg = cfg
        self._http = http if http is not None else requests.Session()
        self._tokens: dict[str, str] | None = None

    def _headers(self, version: str, with_session: bool = True) -> dict:
        headers = {
            "X-IG-API-KEY": self._cfg["api_key"],
            "Accept": "application/json; charset=UTF-8",
            "Content-Type": "application/json; charset=UTF-8",
            "Version": version,
        }
        if with_session and self._tokens:
            headers.update(self._tokens)
        return headers

    def login(self) -> None:
        resp = self._http.post(
            f"{self._cfg['base']}/session",
            json={"identifier": self._cfg["username"], "password": self._cfg["password"]},
            headers=self._headers("2", with_session=False), timeout=TIMEOUT)
        if resp.status_code != 200:
            raise IGError(f"login fallito: HTTP {resp.status_code}{_code(resp)}")
        cst, token = resp.headers.get("CST"), resp.headers.get("X-SECURITY-TOKEN")
        if not cst or not token:
            raise IGError("login senza token di sessione")
        self._tokens = {"CST": cst, "X-SECURITY-TOKEN": token}

    def _json(self, resp, what: str) -> dict:
        if resp.status_code not in (200, 201):
            raise IGError(f"{what}: HTTP {resp.status_code}{_code(resp)}")
        return resp.json()

    def get(self, path: str, version: str, params: dict | None = None) -> dict:
        resp = self._http.get(f"{self._cfg['base']}{path}", headers=self._headers(version),
                              params=params, timeout=TIMEOUT)
        return self._json(resp, path)

    def positions(self) -> list[dict]:
        """Posizioni aperte: lista di dict con dealId, epic, direction, size, level."""
        rows = self.get("/positions", "2").get("positions", [])
        out = []
        for row in rows:
            position, market = row.get("position", {}), row.get("market", {})
            out.append({"dealId": position.get("dealId"), "direction": position.get("direction"),
                        "size": position.get("size"), "level": position.get("level"),
                        "epic": market.get("epic")})
        return out

    def market(self, epic: str) -> dict:
        """Stato, prezzo e regole di un epic. Solo lettura."""
        data = self.get("/markets/" + requests.utils.quote(epic, safe=""), "3")
        snapshot = data.get("snapshot") or {}
        rules = data.get("dealingRules") or {}
        instrument = data.get("instrument") or {}

        def value(node):
            return node.get("value") if isinstance(node, dict) else None

        return {
            "status": snapshot.get("marketStatus"),
            "bid": numero(snapshot.get("bid")),
            "offer": numero(snapshot.get("offer")),
            "update_time": snapshot.get("updateTimeUTC") or snapshot.get("updateTime"),
            "value_of_one_pip": numero(instrument.get("valueOfOnePip")),
            "margin_factor_pct": numero(instrument.get("marginFactor"))
            if instrument.get("marginFactorUnit", "PERCENTAGE") == "PERCENTAGE" else None,
            "min_deal_size": numero(value(rules.get("minDealSize"))),
            "min_stop_distance": numero(value(rules.get("minNormalStopOrLimitDistance"))),
        }

    def open_position(self, body: dict) -> str:
        """POST /positions/otc v2. Restituisce il dealReference; la conferma va letta a parte."""
        resp = self._http.post(f"{self._cfg['base']}/positions/otc", json=body,
                               headers=self._headers("2"), timeout=TIMEOUT)
        return self._json(resp, "apertura").get("dealReference", "")

    def close_position(self, body: dict) -> str:
        """DELETE /positions/otc v1 con dealId. Restituisce il dealReference."""
        resp = self._http.request("DELETE", f"{self._cfg['base']}/positions/otc", json=body,
                                  headers=self._headers("1"), timeout=TIMEOUT)
        return self._json(resp, "chiusura").get("dealReference", "")

    def confirm(self, deal_reference: str) -> dict:
        return self.get("/confirms/" + requests.utils.quote(deal_reference, safe=""), "1")

    def transactions(self, span_seconds: int = 7 * 24 * 3600) -> list[dict]:
        data = self.get("/history/transactions", "2",
                        params={"maxSpanSeconds": span_seconds, "pageSize": 200})
        return data.get("transactions", [])
