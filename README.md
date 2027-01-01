# PAXGUSD 15m Session VWAP × 21 EMA Bot (Delta Exchange India)

Pure Python stdlib (zero pip dependencies) web dashboard & trading bot.

## Features
- Default symbol: **`PAXGUSD`** (PAX Gold Perpetual)
- Default filter: **`no_wknd_consistent_bad`** (*No Weekends + Consistent Bad Hours: `01–03`, `16–17`, `22–00 UTC` = `06:30–08:30`, `21:30–22:30`, `03:30–05:30 IST`*, holding existing positions through blocked hours)
- **Total PnL & All Trades Taken** panel (`/api/trades`)
- **1-Year Backtest Results** button with full trade-by-trade table (`/api/backtest`)
- Separate Demo / Testnet and Live / Production API key slots (stored in `data/config.json`, `chmod 600`)
- Live safety lock required before placing any live orders

## Run
```bash
cd "/Users/adarsh/Documents/Anti gravity files/paxgusd-vwap-ema-bot"
python3 app.py
```
Open **http://127.0.0.1:8080** in your browser.
