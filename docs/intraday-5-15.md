# INTRADAY 5–15 — PAPER ONLY

This scanner is independent from Stella Rossa's macro-calendar workflow. It never
submits an order and does not call IG, Capital.com, IBKR or any other broker.

## Initial watchlist

- Commodities: Gold, Copper, Platinum, WTI, Brent, Wheat, Corn, Soybeans.
- Equity indices: Nasdaq 100 futures, S&P 500 futures, DAX 40 index, Dow futures.
- Forex: USD/JPY, AUD/USD, USD/CAD, USD/CHF, NZD/USD.
- Crypto: Bitcoin, Ethereum, Solana.

Silver and EUR/USD / GBP/USD are excluded from this initial universe. Forex volume is often unavailable in Yahoo's feed, so the session reference may be an equal-weight price proxy rather than a true volume-weighted VWAP.

## Data and cadence

- Yahoo Finance chart endpoint, 1-minute OHLCV bars, aggregated locally into completed 5m and 15m candles.
- GitHub Actions starts a scan every 5 minutes.
- The scanner discards incomplete candles and stale data.
- Yahoo data is indicative and may be delayed, incomplete, unavailable or different from the CFD/contract quote at the user's broker. The 1-minute feed is not a guaranteed real-time execution feed.
- Yahoo does not provide a dependable consolidated bid/ask spread for this universe. Every alert therefore says that spread, contract specification, costs and live broker price must be checked manually. The score is a technical quality score, not a probability of profit.

## Signal rules

A LONG requires:
1. 15m EMA20 > EMA50 and 15m close > EMA20.
2. 5m EMA9 > EMA21 and 5m close > EMA21.
3. 5m close above the session VWAP (or explicitly labelled equal-weight session-price proxy when volume is absent).
4. RSI(14) in 52–68 (48–72 receives partial points).
5. A recent pullback toward EMA21 and a bullish 5m close above the previous candle high.

SHORT is the exact inverse, with RSI 32–48 (28–52 partial points), pullback toward EMA21 and a bearish close below the previous candle low.

## Score (0–100)

| Component | Points |
|---|---:|
| 15m trend | 20 |
| 5m EMA alignment | 15 |
| VWAP / session reference | 15 |
| RSI | 10 |
| ATR as percentage of price | 15 |
| Pullback + confirmation pattern | 15 |
| Data freshness | 10 |

Only scores >= 75 are eligible. This is a rule-based ranking score; it is not a calibrated win probability.

## Entry and risk levels

The entry is a trigger just beyond the completed confirmation candle:
- LONG: confirmation high + max(0.02 × ATR(14), 0.001% of price).
- SHORT: confirmation low − max(0.02 × ATR(14), 0.001% of price).

The stop is the more conservative of 1.2 × ATR and the recent three-candle structural extreme. A trade is rejected if the resulting stop distance exceeds 2.5 × ATR.

- TP1 = 1.5R
- TP2 = 2R
- R = absolute distance between trigger entry and stop.

Levels are indicative and should be recalculated from the broker's executable bid/ask quote before any manual decision.

## Daily controls

- Maximum 3 new signals per Europe/Rome calendar day.
- A given instrument can alert only once per day.
- The highest scores are selected first.
- State is stored in a separate SQLite file: `data/intraday.sqlite3`.
- No auto-order, no position sizing and no automatic trade management.

## Run locally

```bash
python -m oracle.intraday --dry-run   # fetch and print; no Telegram and no state changes
python -m oracle.intraday --send      # send Telegram alerts and persist the daily cap
python -m unittest tests.test_intraday -v
```

GitHub Actions workflow: `.github/workflows/intraday-paper.yml`.
Required repository secrets: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
