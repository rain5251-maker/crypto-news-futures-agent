# Crypto News Futures Agent

An open prototype for a high-participation crypto trading agent that combines:

- curated crypto news feeds
- event tagging and news scoring
- intraday Binance market structure
- committee-style signal aggregation inspired by AI Hedge Fund
- Binance USD-M Futures execution on testnet

This repo packages the work currently being developed on top of `TradingAgents`, with a specific focus on building a reusable `news layer` for crypto trading bots.

## Why This Exists

Most trading bots either:

- ignore news entirely
- consume unstructured text directly
- or rely on a few brittle headlines without source control, deduplication, or event labels

This project takes a different approach:

1. build a curated source whitelist
2. normalize articles into a shared feed
3. dedupe and classify events
4. score the feed by ticker and market regime
5. feed that structure into a committee-style futures agent

The goal is not just to trade, but to train a bot that learns to operate in a realistic crypto information environment.

## Current Scope

Implemented right now:

- curated crypto RSS feed from `CoinDesk`, `Cointelegraph`, `Decrypt`, and `The Defiant`
- ticker alias matching for assets like `BTC`, `ETH`, and `SOL`
- event tags such as `etf`, `listing`, `mainnet`, `unlock`, `exploit`, `regulation`, and `liquidation`
- per-article and per-feed scoring
- markdown + JSON feed exports
- intraday Binance public market data for signal generation
- AIHF-style committee aggregation
- Binance Futures testnet execution
- high-participation training mode with faster flipping and larger simulated sizing

## Repo Layout

- [`integrations/tradingagents`](./integrations/tradingagents): the current integration layer built on top of `TradingAgents`
- [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md): architecture and dataflow
- [`PROGRESS.md`](./PROGRESS.md): active progress log
- [`ROADMAP.md`](./ROADMAP.md): where this is headed
- [`examples`](./examples): sample feed artifacts

## Included Integration Files

The current integration snapshot includes:

- [`futures_agent_workbench.py`](./integrations/tradingagents/futures_agent_workbench.py)
- [`futures_agent_workbench.ps1`](./integrations/tradingagents/futures_agent_workbench.ps1)
- [`workbench_config.json`](./integrations/tradingagents/workbench_config.json)
- [`crypto_news_feed.py`](./integrations/tradingagents/dataflows/crypto_news_feed.py)
- runner scripts under [`integrations/tradingagents/scripts`](./integrations/tradingagents/scripts)

## Example Output

Sample BTC feed output is included here:

- [`examples/btc-feed-sample.md`](./examples/btc-feed-sample.md)
- [`examples/btc-feed-sample.json`](./examples/btc-feed-sample.json)

## Development Status

This is an active prototype, not a polished public release yet.

What is already useful:

- feed construction
- event classification
- agent integration
- testnet training loop

What still needs work:

- exchange announcements as first-class sources
- token/project official blogs and X lists
- stronger event weighting calibration
- portfolio-level position management
- reporting and backtest dashboards

## Notes

This repo is designed around simulation and research first. The current execution layer targets Binance Futures testnet so the strategy can be stressed under higher turnover before any real-money deployment.
