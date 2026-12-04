"""Manda una sola correzione, con testo fisso, sul segnale NFP delle 14:30 del 4 dicembre 2026."""
from .notify import send_telegram

MESSAGE = (
    "⚠️ CORREZIONE sul segnale NFP delle 14:30. "
    "Il dato di novembre è −6.000, contro +92.000 atteso; il 165.000 era quello di ottobre. "
    "Con il dato vero la direzione sarebbe stata LONG, non SHORT. "
    "Il segnale è scaduto: non seguirlo. Ignora anche il promemoria delle 15:30."
)


def main():
    result = send_telegram(MESSAGE)
    print(f"[CORREZIONE] telegram_delivery={result}")
    if result != "delivered":
        raise SystemExit(f"Telegram non consegnato: {result}")


if __name__ == "__main__":
    main()
