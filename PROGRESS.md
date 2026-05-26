# Progress

## 2026-05-26

### Completed

- Built a standalone curated crypto news feed module.
- Added source whitelisting for `CoinDesk`, `Cointelegraph`, `Decrypt`, and `The Defiant`.
- Added ticker matching and alias support for `BTC-USD`, `ETH-USD`, and `SOL-USD`.
- Added event tagging for `etf`, `listing`, `mainnet`, `unlock`, `exploit`, `regulation`, `liquidation`, and more.
- Added per-article and per-feed scoring.
- Added markdown and JSON feed export.
- Integrated the feed into the `AIHF` decision path.
- Switched market data for crypto signals to shorter Binance intraday intervals.
- Added same-cycle flip execution support for futures positions.
- Tuned the bot into a higher-participation training mode on Binance Futures testnet.

### Current Training Profile

- Binance Futures testnet
- intraday crypto signal interval: `15m`
- loop interval: `5m`
- cooldown: `5m`
- leverage: `15x`
- higher max per-trade simulated margin budget

### Current Gaps

- no exchange announcement feed yet
- no official project blog feed yet
- no persistent source reputation model yet
- no event half-life / decay curve tuning yet
- no public dashboard yet

### Why This Matters

The core innovation is that the agent no longer treats “news” as a blob of text. It now consumes a structured crypto feed that can be reused by multiple strategies and future models.
