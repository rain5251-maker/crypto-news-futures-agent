# Architecture

## Overview

The project is organized around five layers:

1. `Source Layer`
2. `Feed Layer`
3. `Signal Layer`
4. `Decision Layer`
5. `Execution Layer`

## 1. Source Layer

The source layer starts with a whitelist of crypto information sources:

- media outlets
- exchange announcements
- project blogs
- selected accounts or feeds later on

The key idea is that the bot should not ingest the entire internet indiscriminately.

## 2. Feed Layer

The feed layer normalizes incoming items into a shared structure:

- title
- summary
- source
- publication time
- matched ticker
- event tags
- event score
- dedupe key

This is the main idea borrowed from “follow-builders”, adapted to crypto.

## 3. Signal Layer

The signal layer combines:

- intraday Binance OHLCV
- event-tagged news feed
- ticker-specific news score
- global crypto context score

This produces structured inputs for strategy logic instead of raw prose.

## 4. Decision Layer

The current decision engine is `AIHF`-style:

- technical analyst
- sentiment analyst
- macro analyst
- style-inspired committee members
- portfolio manager

Each committee member contributes a weighted score. The aggregate score maps into:

- `BUY`
- `OVERWEIGHT`
- `HOLD`
- `UNDERWEIGHT`
- `SELL`

## 5. Execution Layer

The current execution target is:

- Binance USD-M Futures testnet

Features already wired:

- long / short entries
- same-cycle flips
- cooldown logic
- hold-time exits
- leverage and margin presets for training mode

## Current Philosophy

This repo is optimized for learning faster in simulation.

That means:

- shorter intervals
- more trades
- larger simulated sizing
- quicker directional flips

The point is to force the bot to accumulate decision-making experience before reducing position size for live deployment.
