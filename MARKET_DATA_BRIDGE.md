# Jarvis canonical market-data bridge

The multi-asset scanner remains the market-data producer. It uses the existing Binance live tape / OHLCV feed and the independent public Coinbase order-flow feed. It publishes one normalized snapshot per asset containing separate 5m and 15m candles, exchange microstructure, and Coinbase evidence.

The Jarvis website is a downstream consumer. It validates the publisher token, runs the technical analysis once, then fans the same enriched snapshot to the dashboard WebSocket and the Discord chart-board formatter. The website does not create a second spot-price feed.

## Render environment

On the existing `multi-asset-paper-scanner` worker, configure:

- `JARVIS_MARKET_DATA_URL=https://jarvis-enterpris.onrender.com/api/internal/market-data`
- `JARVIS_MARKET_DATA_TOKEN=<the same strong random secret configured on the Jarvis website>`

On the existing `Jarvis-enterpris` web service, configure:

- `JARVIS_MARKET_DATA_TOKEN=<the exact same secret>`
- `DISCORD_MARKET_CHART_WEBHOOK_URL=<the dedicated Discord chart-board webhook>` (optional; `DISCORD_BTC_CHART_WEBHOOK_URL` is also accepted)

Do not commit the token or webhook URL. These variables attach to existing services; no new Render service is required.

## Data flow

1. `poly_multi_asset_bot.py` reads the existing shared live market tape and public Coinbase snapshots.
2. It publishes normalized OHLCV for both timeframes plus order-flow evidence over an authenticated HTTPS POST.
3. The website validates the payload and calculates RSI, Connors RSI, SMA/EMA, volume context, support/resistance, and double-top/bottom state.
4. The same enriched snapshot is broadcast to the existing `/ws/market` dashboard connection and formatted as a compact Discord chart-board embed.
5. Polymarket and Kalshi contract odds remain separate venue data; they are not mislabeled as spot prices.

The bridge is read-only and paper-only. It does not submit orders or modify historical paper-trade records.
