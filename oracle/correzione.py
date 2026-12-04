"""Manda una sola correzione, con testo fisso, sul segnale NFP delle 14:30 del 4 dicembre 2026."""
from .notify import send_telegram

MESSAGE = (
    "⚠️ CORREZIONE al segnale delle 14:30 su oro. "
    "Il dato 165.000 era quello di ottobre, non di novembre. "
    "Ignora il segnale GOLD SHORT e il promemoria delle 15:30."
)


def main():
    result = send_telegram(MESSAGE)
    print(f"[CORREZIONE] telegram_delivery={result}")
    if result != "delivered":
        raise SystemExit(f"Telegram non consegnato: {result}")


if __name__ == "__main__":
    main()
