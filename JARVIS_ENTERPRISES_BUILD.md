# Jarvis Enterprises — separate flagship build

This branch is an isolated, parallel website build. The existing Obsidian website and its worker remain on their current branches/services.

## Product scope
- Independent flagship identity: Jarvis Enterprises.
- Seven crypto markets: BTC, ETH, SOL, XRP, DOGE, BNB, HYPE.
- Isolated 5-minute and 15-minute decision brains, each with its own history and calibration.
- Premium market terminal: live chart, RSI, HH/HL structure, order book, liquidity and whale flow.
- Wall alerts must distinguish executed trade-through from pulled/cancelled orders.
- Initial calls, snipe, scalp, flip-risk, thesis/hold meter.
- Live paper arena with entry, mark, hold time, open/closed status, realized/unrealized P&L.
- Source-linked external market research and conversational assistant.
- Paper-only by default. Live-money execution remains disabled until explicit owner approval and independent validation.

## Engineering constraints
- Do not start a second decision worker. Reuse the existing verified market feed and shared learning database.
- Do not count unresolved positions as wins/losses.
- Preserve original calls and append corrections/flips.
- Never present a missing feed as zero or fabricate prices, trades, orders, fills, P&L, or performance.
- Keep the current Obsidian site and worker unchanged.
- The new UI is a new presentation layer over the existing API/market intelligence; API/auth integration must be validated before public launch.

## Initial UI
The first pass is a responsive terminal with live event stream, market overview/history, independent timeframe call panels, paper account panel, research action, and chat drawer. Data panels show unavailable/awaiting states until real authenticated data arrives.
