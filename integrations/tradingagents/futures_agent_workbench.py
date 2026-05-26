from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from dotenv import load_dotenv

from agent_workbench import (
    AnalysisArtifacts,
    BotCycleSummary,
    BinanceRiskSettings,
    build_tradingagents_config,
    decimal_from_value,
    floor_to_step,
    format_decimal,
    get_analysis_date_for_bot,
    get_selected_analysts,
    ensure_output_dir,
    load_bot_state,
    load_watchlist,
    load_workbench_config,
    parse_utc_datetime,
    read_tickers_file,
    run_single_analysis,
    save_bot_state,
    save_dataframe,
    save_json,
    symbol_in_cooldown,
    ticker_to_binance_symbol,
)
from tradingagents.dataflows.y_finance import get_YFin_data_online
from tradingagents.dataflows.yfinance_news import get_global_news_yfinance, get_news_yfinance
from tradingagents.dataflows.crypto_news_feed import build_crypto_news_feed, render_crypto_news_digest
from tradingagents.dataflows.stockstats_utils import is_crypto_symbol, to_binance_symbol
from tradingagents.execution.binance_futures import (
    BINANCE_FUTURES_BASE_URLS,
    BinanceConfigurationError,
    BinanceFuturesClient,
    FuturesPosition,
    SymbolMeta,
)


DEFAULT_CONFIG_PATH = Path("workbench_config.json")
LONG_SIGNAL_WEIGHTS = {
    "BUY": Decimal("1.0"),
    "OVERWEIGHT": Decimal("0.5"),
}
SHORT_SIGNAL_WEIGHTS = {
    "SELL": Decimal("1.0"),
    "UNDERWEIGHT": Decimal("0.5"),
}
DEFAULT_FUTURES_ANALYSTS = ["market", "social", "news"]
DEFAULT_RULE_MODE = "aihf"
BINANCE_KLINE_INTERVAL_MS = {
    "5m": 5 * 60 * 1000,
    "15m": 15 * 60 * 1000,
    "30m": 30 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
}


@dataclass(slots=True)
class FuturesExecutionRow:
    ticker: str
    binance_symbol: str
    trade_date: str
    decision: str
    target_side: str
    action: str
    mode: str
    network: str
    margin_budget: str
    leverage: int
    available_balance: str
    position_qty_before: str
    price: str
    quantity: str
    status: str
    reason: str
    response_path: str | None


@dataclass(slots=True)
class FuturesSettings:
    network: str
    quote_asset: str
    margin_fraction: Decimal
    max_margin_usdt: Decimal
    leverage: int
    margin_type: str
    base_url: str


@dataclass(slots=True)
class RuleDecisionArtifacts:
    ticker: str
    trade_date: str
    decision: str
    decision_score: float
    output_dir: Path
    summary_path: Path
    state_path: Path
    report_path: Path
    summary: dict[str, Any]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TradingAgents Binance USD-M Futures workbench")
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Path to the workbench JSON config",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    account = subparsers.add_parser("account", help="Show Binance USD-M futures balances and open positions")
    account.add_argument("--network", default=None, help="Binance futures network: testnet or mainnet")

    execute = subparsers.add_parser("execute", help="Route agent signals to Binance USD-M futures")
    _add_shared_run_args(execute)
    _add_execution_args(execute)

    bot = subparsers.add_parser("bot", help="Run an automated Binance USD-M futures trading loop")
    bot.add_argument("--tickers", nargs="*", default=None, help="Space-separated crypto tickers")
    bot.add_argument("--tickers-file", default=None, help="Path to a text file with one ticker per line")
    bot.add_argument("--analysts", nargs="+", default=None, help="Analysts to use: market social news fundamentals")
    bot.add_argument("--research-depth", type=int, default=None, help="Debate rounds for research and risk")
    bot.add_argument("--quick-model", default=None, help="Quick-thinking model")
    bot.add_argument("--deep-model", default=None, help="Deep-thinking model")
    bot.add_argument("--output-language", default=None, help="Report output language")
    _add_execution_args(bot)
    bot.add_argument("--interval-seconds", type=int, default=900, help="Sleep interval between cycles")
    bot.add_argument("--cooldown-minutes", type=int, default=60, help="Minimum minutes between new entries on the same symbol")
    bot.add_argument("--max-cycles", type=int, default=None, help="Optional number of bot cycles before exit")
    bot.add_argument("--force", action="store_true", help="Force re-analysis every cycle")

    news_feed = subparsers.add_parser("news-feed", help="Build the curated crypto news feed for one ticker")
    news_feed.add_argument("--ticker", required=True, help="Crypto ticker, e.g. BTC-USD")
    news_feed.add_argument("--date", required=True, help="Trade date in YYYY-MM-DD")
    news_feed.add_argument("--limit", type=int, default=18, help="Maximum number of feed items to keep")
    return parser


def _add_shared_run_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--date", required=True, help="Trade date in YYYY-MM-DD")
    parser.add_argument("--tickers", nargs="*", default=None, help="Space-separated crypto tickers")
    parser.add_argument("--tickers-file", default=None, help="Path to a text file with one ticker per line")
    parser.add_argument("--analysts", nargs="+", default=None, help="Analysts to use: market social news fundamentals")
    parser.add_argument("--research-depth", type=int, default=None, help="Debate rounds for research and risk")
    parser.add_argument("--quick-model", default=None, help="Quick-thinking model")
    parser.add_argument("--deep-model", default=None, help="Deep-thinking model")
    parser.add_argument("--output-language", default=None, help="Report output language")
    parser.add_argument("--force", action="store_true", help="Re-run analysis even if cached artifacts already exist")


def _add_execution_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--decision-mode", choices=["rules", "llm", "aihf"], default=DEFAULT_RULE_MODE, help="Use rules, aihf, or LLM for trade decisions")
    parser.add_argument("--network", default=None, help="Binance futures network: testnet or mainnet")
    parser.add_argument("--mode", choices=["dry-run", "test-order", "live"], default="dry-run")
    parser.add_argument("--quote-asset", default=None, help="Binance quote asset, default USDT")
    parser.add_argument("--quote-budget", type=float, default=None, help="Manual margin budget for dry-run planning")
    parser.add_argument("--margin-fraction", type=float, default=None, help="Fraction of available quote balance usable as margin")
    parser.add_argument("--max-margin-usdt", type=float, default=None, help="Hard cap for per-trade margin in quote currency")
    parser.add_argument("--leverage", type=int, default=None, help="Initial leverage per symbol")
    parser.add_argument("--margin-type", default=None, help="Margin type: ISOLATED or CROSSED")
    parser.add_argument("--stop-loss-pct", type=float, default=None, help="Stop-loss threshold as a decimal, e.g. 0.02 for 2%")
    parser.add_argument("--take-profit-pct", type=float, default=None, help="Take-profit threshold as a decimal, e.g. 0.04 for 4%")
    parser.add_argument("--max-hold-hours", type=int, default=None, help="Maximum holding time before forced exit")
    parser.add_argument("--confirm-live-mainnet", action="store_true", help="Required together with --mode live --network mainnet")


def resolve_futures_settings(args: argparse.Namespace, config: dict[str, Any]) -> FuturesSettings:
    futures_config = config.get("binance_futures", {})
    network = (getattr(args, "network", None) or futures_config.get("network", "testnet")).lower()
    if network not in BINANCE_FUTURES_BASE_URLS:
        raise ValueError("Binance futures network must be either testnet or mainnet")

    quote_asset = (getattr(args, "quote_asset", None) or futures_config.get("quote_asset", "USDT")).upper()
    arg_margin_fraction = getattr(args, "margin_fraction", None)
    margin_fraction = Decimal(
        str(arg_margin_fraction if arg_margin_fraction is not None else futures_config.get("margin_fraction", 0.9))
    )
    if margin_fraction <= 0 or margin_fraction > 1:
        raise ValueError("margin_fraction must be in the range (0, 1]")

    arg_max_margin = getattr(args, "max_margin_usdt", None)
    max_margin_usdt = Decimal(
        str(arg_max_margin if arg_max_margin is not None else futures_config.get("max_margin_usdt", 25.0))
    )
    if max_margin_usdt <= 0:
        raise ValueError("max_margin_usdt must be greater than 0")

    arg_leverage = getattr(args, "leverage", None)
    leverage = int(arg_leverage if arg_leverage is not None else futures_config.get("leverage", 3))
    if leverage <= 0:
        raise ValueError("leverage must be greater than 0")

    margin_type = str(getattr(args, "margin_type", None) or futures_config.get("margin_type", "ISOLATED")).upper()
    if margin_type not in {"ISOLATED", "CROSSED"}:
        raise ValueError("margin_type must be ISOLATED or CROSSED")

    base_url = futures_config.get(f"{network}_base_url", BINANCE_FUTURES_BASE_URLS[network])
    return FuturesSettings(
        network=network,
        quote_asset=quote_asset,
        margin_fraction=margin_fraction,
        max_margin_usdt=max_margin_usdt,
        leverage=leverage,
        margin_type=margin_type,
        base_url=base_url,
    )


def resolve_risk_settings(args: argparse.Namespace, config: dict[str, Any]) -> BinanceRiskSettings:
    futures_config = config.get("binance_futures", {})
    arg_stop_loss = getattr(args, "stop_loss_pct", None)
    arg_take_profit = getattr(args, "take_profit_pct", None)
    arg_max_hold = getattr(args, "max_hold_hours", None)

    stop_loss_pct = Decimal(
        str(arg_stop_loss if arg_stop_loss is not None else futures_config.get("stop_loss_pct", 0.02))
    )
    take_profit_pct = Decimal(
        str(arg_take_profit if arg_take_profit is not None else futures_config.get("take_profit_pct", 0.04))
    )
    max_hold_hours = int(arg_max_hold if arg_max_hold is not None else futures_config.get("max_hold_hours", 24))

    if stop_loss_pct <= 0 or stop_loss_pct >= 1:
        raise ValueError("stop_loss_pct must be in the range (0, 1)")
    if take_profit_pct <= 0 or take_profit_pct >= 1:
        raise ValueError("take_profit_pct must be in the range (0, 1)")
    if max_hold_hours <= 0:
        raise ValueError("max_hold_hours must be greater than 0")

    return BinanceRiskSettings(
        stop_loss_pct=stop_loss_pct,
        take_profit_pct=take_profit_pct,
        max_hold_hours=max_hold_hours,
    )


def load_crypto_tickers(args: argparse.Namespace, config: dict[str, Any]) -> list[str]:
    if getattr(args, "tickers", None):
        return [ticker.strip().upper() for ticker in args.tickers if ticker.strip()]
    if getattr(args, "tickers_file", None):
        return read_tickers_file(Path(args.tickers_file))
    return load_watchlist(config, "crypto_core")


def get_futures_selected_analysts(args: argparse.Namespace, config: dict[str, Any]) -> list[str]:
    analysts = getattr(args, "analysts", None) or config.get("crypto_analysts", DEFAULT_FUTURES_ANALYSTS)
    return [analyst.strip().lower() for analyst in analysts]


def _parse_csv_report(csv_text: str) -> pd.DataFrame:
    lines = [line for line in csv_text.splitlines() if line and not line.startswith("#")]
    if not lines:
        return pd.DataFrame()
    from io import StringIO
    frame = pd.read_csv(StringIO("\n".join(lines)))
    if "Date" in frame.columns:
        frame["Date"] = pd.to_datetime(frame["Date"], errors="coerce")
    return frame


def _clip_text(text: str, max_chars: int = 900) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "..."


def _score_news_text(news_text: str) -> tuple[int, list[str]]:
    positive_keywords = [
        "etf inflow", "approval", "surge", "higher", "bullish", "adoption",
        "partnership", "funds attract", "options", "breakout", "record high",
    ]
    negative_keywords = [
        "outflow", "dump", "tanks", "hack", "lawsuit", "ban", "sell-off",
        "liquidation", "short", "bleed", "risk-off",
    ]
    lower = news_text.lower()
    score = 0
    reasons: list[str] = []
    for keyword in positive_keywords:
        if keyword in lower:
            score += 1
            reasons.append(f"positive_news:{keyword}")
    for keyword in negative_keywords:
        if keyword in lower:
            score -= 1
            reasons.append(f"negative_news:{keyword}")
    return score, reasons[:8]


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _resolve_signal_weights(config: dict[str, Any]) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    futures_config = config.get("binance_futures", {})
    raw = futures_config.get("signal_weights", {})
    long_weights = {
        "BUY": Decimal(str(raw.get("BUY", "1.0"))),
        "OVERWEIGHT": Decimal(str(raw.get("OVERWEIGHT", "0.75"))),
    }
    short_weights = {
        "SELL": Decimal(str(raw.get("SELL", "1.0"))),
        "UNDERWEIGHT": Decimal(str(raw.get("UNDERWEIGHT", "0.75"))),
    }
    return long_weights, short_weights


def _history_start_date(trade_date: str, lookback_days: int = 180) -> str:
    return (pd.Timestamp(trade_date) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")


def _news_start_date(trade_date: str, lookback_days: int = 7) -> str:
    return (pd.Timestamp(trade_date) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")


def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)
    avg_gain = gains.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = losses.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    rsi = 100 - (100 / (1 + rs))
    return rsi.fillna(50)


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev_close = close.shift(1)
    true_range = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _bollinger(series: pd.Series, period: int = 20, num_std: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series]:
    basis = series.rolling(period).mean()
    deviation = series.rolling(period).std(ddof=0)
    upper = basis + (deviation * num_std)
    lower = basis - (deviation * num_std)
    return basis, upper, lower


def _annualized_volatility(close: pd.Series, lookback: int = 30) -> float:
    returns = close.pct_change().dropna().tail(lookback)
    if len(returns) < 2:
        return 0.0
    return float(returns.std(ddof=0) * (252 ** 0.5))


def _component_signal(score: float, bullish_threshold: float = 0.25, bearish_threshold: float = -0.25) -> str:
    if score >= bullish_threshold:
        return "bullish"
    if score <= bearish_threshold:
        return "bearish"
    return "neutral"


def _component_confidence(score: float) -> int:
    return int(round(_clamp(abs(score), 0.0, 1.0) * 100))


def _load_intraday_crypto_market_df(
    *,
    ticker: str,
    trade_date: str,
    interval: str,
    lookback_days: int,
) -> pd.DataFrame:
    interval_ms = BINANCE_KLINE_INTERVAL_MS.get(interval)
    if interval_ms is None:
        raise ValueError(f"Unsupported Binance interval for agent: {interval}")

    end_dt = pd.Timestamp.now(tz="UTC")
    trade_date_ts = pd.Timestamp(trade_date, tz="UTC")
    if trade_date_ts.date() < end_dt.date():
        end_dt = trade_date_ts + pd.Timedelta(days=1) - pd.Timedelta(minutes=1)

    start_dt = end_dt - pd.Timedelta(days=lookback_days)
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)
    url = "https://api.binance.com/api/v3/klines"
    symbol = to_binance_symbol(ticker)
    rows: list[list[Any]] = []
    cursor = start_ms

    while cursor < end_ms:
        params = {
            "symbol": symbol,
            "interval": interval,
            "startTime": cursor,
            "endTime": end_ms,
            "limit": 1000,
        }
        response = requests.get(url, params=params, timeout=20)
        response.raise_for_status()
        batch = response.json()
        if not batch:
            break
        rows.extend(batch)
        cursor = int(batch[-1][0]) + interval_ms
        if len(batch) < 1000:
            break

    if not rows:
        return pd.DataFrame(columns=["Date", "Open", "High", "Low", "Close", "Volume"])

    frame = pd.DataFrame(
        rows,
        columns=[
            "open_time",
            "Open",
            "High",
            "Low",
            "Close",
            "Volume",
            "close_time",
            "quote_asset_volume",
            "number_of_trades",
            "taker_buy_base_asset_volume",
            "taker_buy_quote_asset_volume",
            "ignore",
        ],
    )
    frame["Date"] = pd.to_datetime(frame["open_time"], unit="ms", utc=True).dt.tz_convert(None)
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame[["Date", "Open", "High", "Low", "Close", "Volume"]].dropna()


def _load_agent_market_df(
    *,
    ticker: str,
    trade_date: str,
    config: dict[str, Any],
) -> pd.DataFrame:
    aihf_config = config.get("aihf", {})
    interval = str(aihf_config.get("crypto_signal_interval", "15m"))
    lookback_days = int(aihf_config.get("history_lookback_days", 21))
    if is_crypto_symbol(ticker):
        return _load_intraday_crypto_market_df(
            ticker=ticker,
            trade_date=trade_date,
            interval=interval,
            lookback_days=lookback_days,
        )
    market_csv = get_YFin_data_online(ticker, _history_start_date(trade_date, lookback_days), trade_date)
    return _parse_csv_report(market_csv)


def build_rule_based_artifact(
    *,
    ticker: str,
    trade_date: str,
    output_root: Path,
) -> RuleDecisionArtifacts:
    ticker_dir = output_root / ticker / trade_date / "rules_mode"
    ticker_dir.mkdir(parents=True, exist_ok=True)
    summary_path = ticker_dir / "summary.json"
    state_path = ticker_dir / "state.json"
    report_path = ticker_dir / "report.md"

    market_csv = get_YFin_data_online(ticker, _history_start_date(trade_date, 180), trade_date)
    market_df = _parse_csv_report(market_csv)
    if market_df.empty or len(market_df) < 25:
        raise ValueError(f"Not enough market data to build rules decision for {ticker}")

    close = market_df["Close"].astype(float)
    high = market_df["High"].astype(float)
    low = market_df["Low"].astype(float)
    volume = market_df["Volume"].astype(float)

    ema_10 = _ema(close, period=10)
    ema_20 = _ema(close, period=20)
    rsi_14 = _rsi(close, period=14)
    atr_14 = _atr(high, low, close, period=14)

    latest_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])
    latest_ema_10 = float(ema_10.iloc[-1])
    latest_ema_20 = float(ema_20.iloc[-1])
    latest_rsi = float(rsi_14.iloc[-1])
    latest_atr = float(atr_14.iloc[-1])
    latest_volume = float(volume.iloc[-1])
    volume_mean_5 = float(volume.tail(5).mean())
    breakout_high_20 = float(high.tail(20).max())
    breakout_low_20 = float(low.tail(20).min())

    ticker_news = get_news_yfinance(ticker, _news_start_date(trade_date, 7), trade_date)
    global_news = get_global_news_yfinance(trade_date, 7, 5)
    news_score_1, news_reasons_1 = _score_news_text(ticker_news)
    news_score_2, news_reasons_2 = _score_news_text(global_news)
    news_score = news_score_1 + news_score_2

    score = 0
    reasons: list[str] = []
    if latest_close > latest_ema_10 > latest_ema_20:
        score += 2
        reasons.append("trend_up:close>ema10>ema20")
    elif latest_close < latest_ema_10 < latest_ema_20:
        score -= 2
        reasons.append("trend_down:close<ema10<ema20")

    if latest_rsi >= 58 and latest_rsi <= 72:
        score += 1
        reasons.append("momentum_up:rsi_strong")
    elif latest_rsi <= 42 and latest_rsi >= 28:
        score -= 1
        reasons.append("momentum_down:rsi_weak")

    if latest_volume > volume_mean_5 * 1.15:
        if latest_close >= prev_close:
            score += 1
            reasons.append("volume_confirms_up_move")
        else:
            score -= 1
            reasons.append("volume_confirms_down_move")

    if latest_close >= breakout_high_20 * 0.995:
        score += 1
        reasons.append("near_20d_breakout_high")
    if latest_close <= breakout_low_20 * 1.005:
        score -= 1
        reasons.append("near_20d_breakout_low")

    score += max(-2, min(2, news_score))
    reasons.extend(news_reasons_1[:3])
    reasons.extend(news_reasons_2[:3])

    if score >= 3:
        decision = "BUY"
        decision_score = 1.0
    elif score == 2:
        decision = "OVERWEIGHT"
        decision_score = 0.5
    elif score <= -3:
        decision = "SELL"
        decision_score = -1.0
    elif score == -2:
        decision = "UNDERWEIGHT"
        decision_score = -0.5
    else:
        decision = "HOLD"
        decision_score = 0.0

    summary = {
        "ticker": ticker,
        "trade_date": trade_date,
        "decision": decision,
        "decision_score": decision_score,
        "mode": "rules",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "inputs": {
            "close": latest_close,
            "ema10": latest_ema_10,
            "ema20": latest_ema_20,
            "rsi14": latest_rsi,
            "atr14": latest_atr,
            "volume": latest_volume,
            "volume_mean_5": volume_mean_5,
            "breakout_high_20": breakout_high_20,
            "breakout_low_20": breakout_low_20,
            "news_score": news_score,
            "rule_score": score,
        },
        "reasons": reasons[:10],
        "paths": {
            "state": str(state_path),
            "report": str(report_path),
        },
    }

    report = "\n".join([
        f"# {ticker} {trade_date} Rules Decision",
        f"- Decision: `{decision}`",
        f"- Score: `{score}`",
        f"- Close: `{latest_close}`",
        f"- EMA10 / EMA20: `{latest_ema_10}` / `{latest_ema_20}`",
        f"- RSI14: `{latest_rsi}`",
        f"- ATR14: `{latest_atr}`",
        "",
        "## Reasons",
        *[f"- {reason}" for reason in reasons[:10]],
        "",
        "## Ticker News Snapshot",
        _clip_text(ticker_news, 2400),
        "",
        "## Global Crypto News Snapshot",
        _clip_text(global_news, 2400),
    ]) + "\n"

    save_json(summary, summary_path)
    save_json(
        {
            "summary": summary,
            "market_rows": len(market_df),
            "ticker_news": ticker_news,
            "global_news": global_news,
        },
        state_path,
    )
    report_path.write_text(report, encoding="utf-8")

    return RuleDecisionArtifacts(
        ticker=ticker,
        trade_date=trade_date,
        decision=decision,
        decision_score=decision_score,
        output_dir=ticker_dir,
        summary_path=summary_path,
        state_path=state_path,
        report_path=report_path,
        summary=summary,
    )


def build_aihf_artifact(
    *,
    ticker: str,
    trade_date: str,
    output_root: Path,
    config: dict[str, Any],
) -> RuleDecisionArtifacts:
    ticker_dir = output_root / ticker / trade_date / "aihf_mode"
    ticker_dir.mkdir(parents=True, exist_ok=True)
    summary_path = ticker_dir / "summary.json"
    state_path = ticker_dir / "state.json"
    report_path = ticker_dir / "report.md"

    aihf_config = config.get("aihf", {})
    history_days = int(aihf_config.get("history_lookback_days", 21))
    news_days = int(aihf_config.get("news_lookback_days", 7))
    market_df = _load_agent_market_df(ticker=ticker, trade_date=trade_date, config=config)
    if market_df.empty or len(market_df) < 80:
        raise ValueError(f"Not enough market data to build AIHF decision for {ticker}")

    close = market_df["Close"].astype(float)
    high = market_df["High"].astype(float)
    low = market_df["Low"].astype(float)
    volume = market_df["Volume"].astype(float)

    ema_8 = _ema(close, period=8)
    ema_21 = _ema(close, period=21)
    ema_55 = _ema(close, period=55)
    rsi_14 = _rsi(close, period=14)
    atr_14 = _atr(high, low, close, period=14)
    bb_basis, bb_upper, bb_lower = _bollinger(close, period=20, num_std=2.0)

    latest_close = float(close.iloc[-1])
    latest_volume = float(volume.iloc[-1])
    latest_ema_8 = float(ema_8.iloc[-1])
    latest_ema_21 = float(ema_21.iloc[-1])
    latest_ema_55 = float(ema_55.iloc[-1])
    latest_rsi = float(rsi_14.iloc[-1])
    latest_atr = float(atr_14.iloc[-1])
    latest_bb_upper = float(bb_upper.iloc[-1]) if pd.notna(bb_upper.iloc[-1]) else latest_close
    latest_bb_lower = float(bb_lower.iloc[-1]) if pd.notna(bb_lower.iloc[-1]) else latest_close
    atr_pct = (latest_atr / latest_close) if latest_close else 0.0
    annualized_vol = _annualized_volatility(close, lookback=30)
    volume_ratio = latest_volume / max(float(volume.tail(20).mean()), 1.0)

    ret_5 = (close.iloc[-1] / close.iloc[-6] - 1.0) if len(close) >= 6 else 0.0
    ret_10 = (close.iloc[-1] / close.iloc[-11] - 1.0) if len(close) >= 11 else 0.0
    ret_20 = (close.iloc[-1] / close.iloc[-21] - 1.0) if len(close) >= 21 else 0.0
    z_basis = close.tail(50).mean()
    z_std = close.tail(50).std(ddof=0)
    z_score = ((latest_close - z_basis) / z_std) if z_std else 0.0
    bb_position = ((latest_close - latest_bb_lower) / max(latest_bb_upper - latest_bb_lower, 1e-9))

    news_feed = build_crypto_news_feed(
        ticker=ticker,
        start_date=_news_start_date(trade_date, news_days),
        end_date=trade_date,
        config=config,
        limit=18,
        include_global=True,
    )
    ticker_news = render_crypto_news_digest(
        {
            **news_feed,
            "items": news_feed.get("ticker_items", []),
            "tag_counts": {
                tag: count
                for tag, count in news_feed.get("tag_counts", {}).items()
                if any(tag in (item.get("tags") or []) for item in news_feed.get("ticker_items", []))
            },
            "source_counts": {
                source: count
                for source, count in news_feed.get("source_counts", {}).items()
            },
        },
        max_items=8,
    )
    global_news = render_crypto_news_digest(
        {
            **news_feed,
            "items": news_feed.get("global_items", []),
        },
        max_items=8,
    )
    ticker_news_score = float(news_feed.get("matched_score", 0.0))
    global_news_score = float(news_feed.get("total_score", 0.0) - news_feed.get("matched_score", 0.0))
    ticker_news_reasons = [f"feed_tag:{tag}" for tag in list(news_feed.get("tag_counts", {}).keys())[:4]]
    global_news_reasons = [f"feed_source:{source}" for source in list(news_feed.get("source_counts", {}).keys())[:4]]

    trend_score = 0.0
    if latest_close > latest_ema_8 > latest_ema_21 > latest_ema_55:
        trend_score += 1.0
    elif latest_close < latest_ema_8 < latest_ema_21 < latest_ema_55:
        trend_score -= 1.0
    else:
        trend_score += _clamp((latest_close - latest_ema_21) / max(latest_close * 0.02, 1e-9), -0.5, 0.5)

    momentum_raw = (ret_5 * 0.45) + (ret_10 * 0.35) + (ret_20 * 0.20)
    momentum_score = _clamp(momentum_raw * 8.0, -1.0, 1.0)
    if volume_ratio > 1.2:
        momentum_score = _clamp(momentum_score * 1.15, -1.0, 1.0)

    mean_reversion_score = 0.0
    if z_score <= -1.6 and bb_position <= 0.2 and latest_rsi <= 40:
        mean_reversion_score = _clamp(abs(z_score) / 3.0, 0.0, 1.0)
    elif z_score >= 1.6 and bb_position >= 0.8 and latest_rsi >= 60:
        mean_reversion_score = -_clamp(abs(z_score) / 3.0, 0.0, 1.0)

    sentiment_score = _clamp((ticker_news_score * 0.65 + global_news_score * 0.35) / 3.5, -1.0, 1.0)
    macro_score = _clamp(((1 if ret_20 > 0 else -1 if ret_20 < 0 else 0) * 0.55) + (global_news_score / 4.5), -1.0, 1.0)

    if annualized_vol >= 1.15 or atr_pct >= 0.09:
        risk_multiplier = 0.82
        risk_score = -0.35
    elif annualized_vol >= 0.85 or atr_pct >= 0.06:
        risk_multiplier = 0.95
        risk_score = -0.18
    elif annualized_vol <= 0.45 and atr_pct <= 0.03:
        risk_multiplier = 1.35
        risk_score = 0.28
    else:
        risk_multiplier = 1.12
        risk_score = 0.08

    committee_weights = {
        "technical_analyst": 0.22,
        "sentiment_analyst": 0.14,
        "macro_analyst": 0.12,
        "stanley_druckenmiller": 0.16,
        "cathie_wood": 0.10,
        "michael_burry": 0.10,
        "nassim_taleb": 0.10,
        "portfolio_manager": 0.06,
    }
    committee_weights.update(aihf_config.get("committee_weights", {}))

    committee_scores = {
        "technical_analyst": _clamp((trend_score * 0.45) + (momentum_score * 0.35) + (mean_reversion_score * 0.20), -1.0, 1.0),
        "sentiment_analyst": sentiment_score,
        "macro_analyst": macro_score,
        "stanley_druckenmiller": _clamp((trend_score * 0.55) + (momentum_score * 0.45), -1.0, 1.0),
        "cathie_wood": _clamp((momentum_score * 0.55) + (sentiment_score * 0.30) + (macro_score * 0.15), -1.0, 1.0),
        "michael_burry": _clamp((-mean_reversion_score * 0.75) + (-sentiment_score * 0.25), -1.0, 1.0),
        "nassim_taleb": _clamp(risk_score, -1.0, 1.0),
        "portfolio_manager": _clamp(((trend_score + momentum_score + sentiment_score + macro_score) / 4.0) * risk_multiplier, -1.0, 1.0),
    }

    weighted_score = 0.0
    total_weight = 0.0
    for name, score in committee_scores.items():
        weight = float(committee_weights.get(name, 0.0))
        weighted_score += score * weight
        total_weight += weight
    aggregate_score = weighted_score / total_weight if total_weight else 0.0
    aggregate_score = _clamp(aggregate_score * risk_multiplier, -1.0, 1.0)

    buy_threshold = float(aihf_config.get("buy_threshold", 0.42))
    overweight_threshold = float(aihf_config.get("overweight_threshold", 0.08))
    sell_threshold = float(aihf_config.get("sell_threshold", -0.42))
    underweight_threshold = float(aihf_config.get("underweight_threshold", -0.08))

    if aggregate_score >= buy_threshold:
        decision = "BUY"
        decision_score = 1.0
    elif aggregate_score >= overweight_threshold:
        decision = "OVERWEIGHT"
        decision_score = 0.5
    elif aggregate_score <= sell_threshold:
        decision = "SELL"
        decision_score = -1.0
    elif aggregate_score <= underweight_threshold:
        decision = "UNDERWEIGHT"
        decision_score = -0.5
    else:
        decision = "HOLD"
        decision_score = 0.0

    component_payload = {
        name: {
            "signal": _component_signal(score),
            "confidence": _component_confidence(score),
            "score": round(score, 4),
            "weight": round(float(committee_weights.get(name, 0.0)), 4),
        }
        for name, score in committee_scores.items()
    }

    reasons = [
        f"trend_score={trend_score:.2f}",
        f"momentum_score={momentum_score:.2f}",
        f"mean_reversion_score={mean_reversion_score:.2f}",
        f"sentiment_score={sentiment_score:.2f}",
        f"macro_score={macro_score:.2f}",
        f"risk_multiplier={risk_multiplier:.2f}",
        *ticker_news_reasons[:3],
        *global_news_reasons[:3],
    ]

    summary = {
        "ticker": ticker,
        "trade_date": trade_date,
        "decision": decision,
        "decision_score": decision_score,
        "mode": "aihf",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "inputs": {
            "close": latest_close,
            "ema8": latest_ema_8,
            "ema21": latest_ema_21,
            "ema55": latest_ema_55,
            "rsi14": latest_rsi,
            "atr14": latest_atr,
            "atr_pct": atr_pct,
            "annualized_volatility": annualized_vol,
            "volume_ratio": volume_ratio,
            "ret_5": ret_5,
            "ret_10": ret_10,
            "ret_20": ret_20,
            "z_score": z_score,
            "bb_position": bb_position,
            "ticker_news_score": ticker_news_score,
            "global_news_score": global_news_score,
            "feed_tag_counts": news_feed.get("tag_counts", {}),
            "feed_source_counts": news_feed.get("source_counts", {}),
            "aggregate_score": aggregate_score,
            "risk_multiplier": risk_multiplier,
        },
        "committee": component_payload,
        "news_feed": {
            "matched_score": news_feed.get("matched_score", 0.0),
            "total_score": news_feed.get("total_score", 0.0),
            "tag_counts": news_feed.get("tag_counts", {}),
            "source_counts": news_feed.get("source_counts", {}),
            "items": news_feed.get("items", [])[:10],
        },
        "reasons": reasons[:12],
        "paths": {
            "state": str(state_path),
            "report": str(report_path),
        },
    }

    report_lines = [
        f"# {ticker} {trade_date} AIHF Committee Decision",
        f"- Decision: `{decision}`",
        f"- Aggregate Score: `{aggregate_score:.3f}`",
        f"- Risk Multiplier: `{risk_multiplier:.2f}`",
        f"- Close: `{latest_close}`",
        f"- EMA8 / EMA21 / EMA55: `{latest_ema_8}` / `{latest_ema_21}` / `{latest_ema_55}`",
        f"- RSI14: `{latest_rsi}`",
        f"- ATR14 / ATR%: `{latest_atr}` / `{atr_pct:.4f}`",
        f"- Annualized Volatility: `{annualized_vol:.4f}`",
        "",
        "## Committee Votes",
    ]
    for name, payload in component_payload.items():
        report_lines.append(
            f"- `{name}`: `{payload['signal']}` score `{payload['score']}` confidence `{payload['confidence']}` weight `{payload['weight']}`"
        )
    report_lines.extend(
        [
            "",
            "## Reasons",
            *[f"- {reason}" for reason in reasons[:12]],
            "",
            "## Ticker News Snapshot",
            _clip_text(ticker_news, 2400),
            "",
            "## Global Crypto News Snapshot",
            _clip_text(global_news, 2400),
        ]
    )
    report = "\n".join(report_lines) + "\n"

    save_json(summary, summary_path)
    save_json(
        {
            "summary": summary,
            "market_rows": len(market_df),
            "ticker_news": ticker_news,
            "global_news": global_news,
            "news_feed": news_feed,
            "committee_scores": committee_scores,
        },
        state_path,
    )
    report_path.write_text(report, encoding="utf-8")

    return RuleDecisionArtifacts(
        ticker=ticker,
        trade_date=trade_date,
        decision=decision,
        decision_score=decision_score,
        output_dir=ticker_dir,
        summary_path=summary_path,
        state_path=state_path,
        report_path=report_path,
        summary=summary,
    )


def build_decision_artifacts(
    *,
    tickers: list[str],
    trade_date: str,
    args: argparse.Namespace,
    config: dict[str, Any],
    ta_config: dict[str, Any],
    output_root: Path,
    selected_analysts: list[str],
    force: bool,
) -> list[AnalysisArtifacts | RuleDecisionArtifacts]:
    if getattr(args, "decision_mode", DEFAULT_RULE_MODE) == "llm":
        return [
            run_single_analysis(
                ticker=ticker,
                trade_date=trade_date,
                selected_analysts=selected_analysts,
                ta_config=ta_config,
                output_root=output_root,
                force=force,
            )
            for ticker in tickers
        ]
    if getattr(args, "decision_mode", DEFAULT_RULE_MODE) == "aihf":
        return [
            build_aihf_artifact(
                ticker=ticker,
                trade_date=trade_date,
                output_root=output_root,
                config=config,
            )
            for ticker in tickers
        ]
    return [
        build_rule_based_artifact(
            ticker=ticker,
            trade_date=trade_date,
            output_root=output_root,
        )
        for ticker in tickers
    ]


def run_crypto_news_feed_report(
    *,
    ticker: str,
    trade_date: str,
    limit: int,
    config: dict[str, Any],
    output_root: Path,
) -> tuple[Path, Path]:
    news_days = int(config.get("aihf", {}).get("news_lookback_days", 7))
    ticker_dir = output_root / ticker / trade_date / "crypto_news_feed"
    ticker_dir.mkdir(parents=True, exist_ok=True)
    feed = build_crypto_news_feed(
        ticker=ticker,
        start_date=_news_start_date(trade_date, news_days),
        end_date=trade_date,
        config=config,
        limit=limit,
        include_global=True,
    )
    json_path = ticker_dir / "feed.json"
    report_path = ticker_dir / "feed.md"
    save_json(feed, json_path)
    report_path.write_text(render_crypto_news_digest(feed, max_items=limit), encoding="utf-8")
    return json_path, report_path


def run_account(client: BinanceFuturesClient) -> pd.DataFrame:
    payload = client.get_account()
    rows: list[dict[str, Any]] = []
    for entry in payload.get("assets", []):
        available = decimal_from_value(entry["availableBalance"])
        wallet = decimal_from_value(entry["walletBalance"])
        if available == 0 and wallet == 0:
            continue
        rows.append(
            {
                "asset": entry["asset"],
                "wallet_balance": format_decimal(wallet),
                "available_balance": format_decimal(available),
                "unrealized_profit": format_decimal(decimal_from_value(entry["unrealizedProfit"])),
            }
        )
    return pd.DataFrame(rows)


def infer_target_side(decision: str) -> str:
    if decision in LONG_SIGNAL_WEIGHTS:
        return "long"
    if decision in SHORT_SIGNAL_WEIGHTS:
        return "short"
    return "flat"


def get_position_state(symbol_state: dict[str, Any]) -> tuple[str, Decimal]:
    side = str(symbol_state.get("position_side", "flat")).lower()
    quantity = decimal_from_value(symbol_state.get("position_qty", "0"))
    if quantity <= 0 or side not in {"long", "short"}:
        return "flat", Decimal("0")
    return side, quantity


def evaluate_exit_reason(
    *,
    side: str,
    entry_price: Decimal,
    price: Decimal,
    entry_time: datetime | None,
    now_utc: datetime,
    risk: BinanceRiskSettings,
) -> str | None:
    if side == "long":
        if price <= entry_price * (Decimal("1") - risk.stop_loss_pct):
            return f"Long stop loss triggered at {format_decimal(risk.stop_loss_pct * Decimal('100'))}%"
        if price >= entry_price * (Decimal("1") + risk.take_profit_pct):
            return f"Long take profit triggered at {format_decimal(risk.take_profit_pct * Decimal('100'))}%"
    elif side == "short":
        if price >= entry_price * (Decimal("1") + risk.stop_loss_pct):
            return f"Short stop loss triggered at {format_decimal(risk.stop_loss_pct * Decimal('100'))}%"
        if price <= entry_price * (Decimal("1") - risk.take_profit_pct):
            return f"Short take profit triggered at {format_decimal(risk.take_profit_pct * Decimal('100'))}%"

    if entry_time and now_utc >= (entry_time + timedelta(hours=risk.max_hold_hours)):
        return f"Max hold time reached at {risk.max_hold_hours} hours"
    return None


def build_futures_quantity(
    symbol_meta: SymbolMeta,
    desired_margin: Decimal,
    leverage: int,
    price: Decimal,
    max_margin_usdt: Decimal,
) -> Decimal | None:
    market_filter = symbol_meta.filter("MARKET_LOT_SIZE") or symbol_meta.filter("LOT_SIZE")
    step_size = decimal_from_value(market_filter.get("stepSize", "0"))
    min_qty = decimal_from_value(market_filter.get("minQty", "0"))

    effective_margin = min(desired_margin, max_margin_usdt)
    if effective_margin <= 0 or price <= 0:
        return None

    notional = effective_margin * Decimal(leverage)
    raw_qty = notional / price
    quantity = floor_to_step(raw_qty, step_size) if step_size else raw_qty
    if quantity <= 0 or quantity < min_qty:
        return None

    min_notional = Decimal("0")
    if "MIN_NOTIONAL" in symbol_meta.filters:
        rules = symbol_meta.filters["MIN_NOTIONAL"]
        min_notional = decimal_from_value(rules.get("notional", rules.get("minNotional", "0")))
    elif "NOTIONAL" in symbol_meta.filters:
        min_notional = decimal_from_value(symbol_meta.filters["NOTIONAL"].get("minNotional", "0"))
    if min_notional and (quantity * price) < min_notional:
        return None
    return quantity


def update_symbol_state_after_trade(
    *,
    symbol_state: dict[str, Any],
    action: str,
    status: str,
    side: str,
    quantity: Decimal | None,
    price: Decimal,
    now_utc: datetime,
) -> None:
    if status not in {"submitted", "validated", "planned"}:
        return

    symbol_state["last_trade_at"] = now_utc.isoformat().replace("+00:00", "Z")
    symbol_state["last_action"] = action
    symbol_state["last_seen_price"] = format_decimal(price)
    symbol_state["last_seen_at"] = now_utc.isoformat().replace("+00:00", "Z")

    if action == "open":
        symbol_state["position_side"] = side
        symbol_state["position_qty"] = format_decimal(quantity or Decimal("0"))
        symbol_state["entry_price"] = format_decimal(price)
        symbol_state["entry_time"] = now_utc.isoformat().replace("+00:00", "Z")
    elif action == "close":
        symbol_state["position_side"] = "flat"
        symbol_state["position_qty"] = "0"
        symbol_state["entry_price"] = None
        symbol_state["entry_time"] = None


def execute_futures_signal_artifacts(
    *,
    artifacts: list[AnalysisArtifacts],
    args: argparse.Namespace,
    config: dict[str, Any],
    output_root: Path,
    bot_state: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, Path]:
    settings = resolve_futures_settings(args, config)
    risk = resolve_risk_settings(args, config)
    long_signal_weights, short_signal_weights = _resolve_signal_weights(config)
    allow_same_cycle_flip = bool(config.get("binance_futures", {}).get("allow_same_cycle_flip", True))
    if args.mode == "live" and settings.network == "mainnet" and not args.confirm_live_mainnet:
        raise BinanceConfigurationError("Refusing mainnet live orders without --confirm-live-mainnet.")

    client = BinanceFuturesClient(network=settings.network, base_url=settings.base_url)
    client.ping()

    balances: dict[str, dict[str, Decimal]] = {}
    has_keys = bool(client.api_key and client.api_secret)
    use_account = args.mode in {"test-order", "live"} or (args.mode == "dry-run" and has_keys and args.quote_budget is None)
    if use_account:
        balances = client.get_balances()

    manual_budget = Decimal(str(args.quote_budget or 0))
    available_balance = balances.get(settings.quote_asset, {}).get("available_balance", Decimal("0"))
    total_margin_budget = available_balance if use_account else manual_budget
    margin_budget = total_margin_budget * settings.margin_fraction

    active = [a for a in artifacts if a.decision in long_signal_weights or a.decision in short_signal_weights]
    total_weight = sum(
        long_signal_weights.get(item.decision, short_signal_weights.get(item.decision, Decimal("0")))
        for item in active
    ) or Decimal("0")

    run_dir = output_root / "_binance_futures_runs" / artifacts[0].trade_date / datetime.now().strftime("%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(UTC)
    rows: list[FuturesExecutionRow] = []

    for artifact in artifacts:
        binance_symbol = ticker_to_binance_symbol(artifact.ticker, settings.quote_asset)
        response_path: Path | None = None
        action = "hold"
        quantity: Decimal | None = None
        effective_price: Decimal | None = None
        effective_quantity: Decimal | None = None
        signal_weight = long_signal_weights.get(artifact.decision, short_signal_weights.get(artifact.decision, Decimal("0")))
        reason = ""
        status = "skipped"
        response: dict[str, Any] | None = None

        try:
            symbol_meta = client.get_symbol_meta(binance_symbol)
            price = client.get_price(binance_symbol)
        except Exception as exc:
            rows.append(
                FuturesExecutionRow(
                    ticker=artifact.ticker,
                    binance_symbol=binance_symbol,
                    trade_date=artifact.trade_date,
                    decision=artifact.decision,
                    target_side="flat",
                    action="skip",
                    mode=args.mode,
                    network=settings.network,
                    margin_budget=format_decimal(total_margin_budget),
                    leverage=settings.leverage,
                    available_balance=format_decimal(available_balance),
                    position_qty_before="0",
                    price="0",
                    quantity="0",
                    status="error",
                    reason=str(exc),
                    response_path=None,
                )
            )
            continue

        symbol_state = (bot_state or {}).get("symbols", {}).get(binance_symbol, {})
        if args.mode == "live" and has_keys:
            live_position = client.get_position(binance_symbol)
            current_side = live_position.side if live_position else "flat"
            current_qty = live_position.abs_quantity if live_position else Decimal("0")
            entry_price = live_position.entry_price if live_position else Decimal("0")
            entry_time = parse_utc_datetime(symbol_state.get("entry_time"))
        else:
            current_side, current_qty = get_position_state(symbol_state)
            entry_price = decimal_from_value(symbol_state.get("entry_price", "0"))
            entry_time = parse_utc_datetime(symbol_state.get("entry_time"))

        target_side = infer_target_side(artifact.decision)
        cooldown_minutes = getattr(args, "cooldown_minutes", 0)
        in_cooldown = cooldown_minutes > 0 and symbol_in_cooldown(symbol_state, cooldown_minutes, now_utc)
        forced_exit_reason = None
        if current_side in {"long", "short"} and entry_price > 0:
            forced_exit_reason = evaluate_exit_reason(
                side=current_side,
                entry_price=entry_price,
                price=price,
                entry_time=entry_time,
                now_utc=now_utc,
                risk=risk,
            )

        if forced_exit_reason:
            action = "close"
            quantity = current_qty
            close_side = "SELL" if current_side == "long" else "BUY"
            if quantity <= 0:
                reason = f"{forced_exit_reason}; no position size available"
            elif args.mode == "dry-run":
                status = "planned"
                reason = forced_exit_reason
            else:
                response = client.create_market_order(
                    symbol=binance_symbol,
                    side=close_side,
                    quantity=quantity,
                    reduce_only=True,
                    test=args.mode == "test-order",
                )
                status = "submitted" if args.mode == "live" else "validated"
                reason = forced_exit_reason
        elif current_side in {"long", "short"} and target_side not in {"flat", current_side}:
            action = "flip" if allow_same_cycle_flip and target_side in {"long", "short"} and total_weight > 0 else "close"
            quantity = current_qty
            close_side = "SELL" if current_side == "long" else "BUY"
            desired_margin = margin_budget * (signal_weight / total_weight) if total_weight > 0 else Decimal("0")
            flip_quantity = build_futures_quantity(
                symbol_meta=symbol_meta,
                desired_margin=desired_margin,
                leverage=settings.leverage,
                price=price,
                max_margin_usdt=settings.max_margin_usdt,
            ) if action == "flip" else None
            if args.mode == "dry-run":
                status = "planned"
                if action == "flip" and flip_quantity is not None and flip_quantity > 0:
                    quantity = flip_quantity
                    reason = f"Opposite signal {artifact.decision}; dry-run flip from {current_side} to {target_side}"
                else:
                    reason = f"Opposite signal {artifact.decision}; closing {current_side} before any flip"
            else:
                close_payload = client.create_market_order(
                    symbol=binance_symbol,
                    side=close_side,
                    quantity=quantity,
                    reduce_only=True,
                    test=args.mode == "test-order",
                )
                response = {"close": close_payload}
                status = "submitted" if args.mode == "live" else "validated"
                if action == "flip" and flip_quantity is not None and flip_quantity > 0:
                    margin_payload = client.set_margin_type(binance_symbol, settings.margin_type)
                    leverage_payload = client.set_leverage(binance_symbol, settings.leverage)
                    open_side = "BUY" if target_side == "long" else "SELL"
                    open_payload = client.create_market_order(
                        symbol=binance_symbol,
                        side=open_side,
                        quantity=flip_quantity,
                        reduce_only=False,
                        test=args.mode == "test-order",
                    )
                    response["flip_open"] = {
                        "margin_type": margin_payload,
                        "leverage": leverage_payload,
                        "order": open_payload,
                    }
                    quantity = flip_quantity
                    reason = f"Opposite signal {artifact.decision}; flipped from {current_side} to {target_side}"
                else:
                    action = "close"
                    reason = f"Opposite signal {artifact.decision}; closing {current_side} before any flip"
        elif current_side in {"long", "short"} and target_side == current_side:
            reason = f"Existing {current_side} position already aligned with {artifact.decision}"
        elif current_side in {"long", "short"} and target_side == "flat":
            reason = "HOLD signal while position is open; no forced action"
        elif in_cooldown and target_side != "flat":
            reason = f"Symbol cooldown active for {cooldown_minutes} minutes"
        elif target_side in {"long", "short"} and total_weight > 0:
            action = "open"
            desired_margin = margin_budget * (signal_weight / total_weight)
            quantity = build_futures_quantity(
                symbol_meta=symbol_meta,
                desired_margin=desired_margin,
                leverage=settings.leverage,
                price=price,
                max_margin_usdt=settings.max_margin_usdt,
            )
            if quantity is None or quantity <= 0:
                reason = "Desired margin did not satisfy Binance futures min notional or precision rules"
            elif args.mode == "dry-run":
                status = "planned"
                reason = f"Dry-run open {target_side}"
            else:
                margin_payload = client.set_margin_type(binance_symbol, settings.margin_type)
                leverage_payload = client.set_leverage(binance_symbol, settings.leverage)
                side = "BUY" if target_side == "long" else "SELL"
                order_payload = client.create_market_order(
                    symbol=binance_symbol,
                    side=side,
                    quantity=quantity,
                    reduce_only=False,
                    test=args.mode == "test-order",
                )
                response = {
                    "margin_type": margin_payload,
                    "leverage": leverage_payload,
                    "order": order_payload,
                }
                status = "submitted" if args.mode == "live" else "validated"
                reason = f"Opened {target_side} with leverage {settings.leverage}"
        else:
            reason = "HOLD signal produces no futures order"

        if response is not None:
            response_path = run_dir / f"{artifact.ticker}_{action}.json"
            save_json(response, response_path)

        if bot_state is not None:
            bot_state.setdefault("symbols", {}).setdefault(binance_symbol, {})
            tracked = bot_state["symbols"][binance_symbol]
            tracked["last_decision"] = artifact.decision
            tracked["last_seen_price"] = format_decimal(price)
            tracked["last_seen_at"] = now_utc.isoformat().replace("+00:00", "Z")
            if status == "submitted" and args.mode == "live" and action in {"open", "close", "flip"}:
                refreshed_position = client.get_position(binance_symbol)
                if action in {"open", "flip"} and refreshed_position is not None:
                    effective_quantity = refreshed_position.abs_quantity
                    effective_price = refreshed_position.entry_price
                elif action == "close":
                    effective_quantity = current_qty
                    effective_price = price
            if status in {"submitted", "validated", "planned"} and action in {"open", "close", "flip"}:
                update_symbol_state_after_trade(
                    symbol_state=tracked,
                    action="open" if action == "flip" else action,
                    status=status,
                    side=target_side if action in {"open", "flip"} else "flat",
                    quantity=effective_quantity if effective_quantity is not None else quantity,
                    price=effective_price if effective_price is not None else price,
                    now_utc=now_utc,
                )

        rows.append(
            FuturesExecutionRow(
                ticker=artifact.ticker,
                binance_symbol=binance_symbol,
                trade_date=artifact.trade_date,
                decision=artifact.decision,
                target_side=target_side,
                action=action,
                mode=args.mode,
                network=settings.network,
                margin_budget=format_decimal(total_margin_budget),
                leverage=settings.leverage,
                available_balance=format_decimal(available_balance),
                position_qty_before=format_decimal(current_qty),
                price=format_decimal(price),
                quantity=format_decimal(effective_quantity if effective_quantity is not None else quantity) if (effective_quantity is not None or quantity is not None) else "0",
                status=status,
                reason=reason,
                response_path=str(response_path) if response_path else None,
            )
        )

    frame = pd.DataFrame([asdict(row) for row in rows])
    summary_path = run_dir / "execution_summary.csv"
    save_dataframe(frame, summary_path)
    return frame, summary_path


def run_futures_execution(
    *,
    args: argparse.Namespace,
    config: dict[str, Any],
    ta_config: dict[str, Any],
    output_root: Path,
    selected_analysts: list[str],
) -> tuple[pd.DataFrame, Path]:
    tickers = load_crypto_tickers(args, config)
    artifacts = build_decision_artifacts(
        tickers=tickers,
        trade_date=args.date,
        args=args,
        config=config,
        ta_config=ta_config,
        output_root=output_root,
        selected_analysts=selected_analysts,
        force=args.force,
    )
    return execute_futures_signal_artifacts(
        artifacts=artifacts,
        args=args,
        config=config,
        output_root=output_root,
    )


def run_futures_bot(
    *,
    args: argparse.Namespace,
    config: dict[str, Any],
    ta_config: dict[str, Any],
    output_root: Path,
    selected_analysts: list[str],
) -> Path:
    settings = resolve_futures_settings(args, config)
    if args.mode == "live" and settings.network == "mainnet" and not args.confirm_live_mainnet:
        raise BinanceConfigurationError("Refusing mainnet live orders without --confirm-live-mainnet.")

    tickers = load_crypto_tickers(args, config)
    bot_dir = output_root / "_binance_futures_bot"
    bot_dir.mkdir(parents=True, exist_ok=True)
    state_path = bot_dir / f"state_{settings.network}_{args.mode}.json"
    bot_state = load_bot_state(state_path)
    cycle = 0

    while True:
        cycle += 1
        started_at = datetime.now(UTC)
        analysis_date = get_analysis_date_for_bot()

        artifacts = build_decision_artifacts(
            tickers=tickers,
            trade_date=analysis_date,
            args=args,
            config=config,
            ta_config=ta_config,
            output_root=output_root,
            selected_analysts=selected_analysts,
            force=True,
        )

        frame, summary_path = execute_futures_signal_artifacts(
            artifacts=artifacts,
            args=args,
            config=config,
            output_root=output_root,
            bot_state=bot_state,
        )

        bot_state["cycles"].append(
            asdict(
                BotCycleSummary(
                    cycle=cycle,
                    analysis_date=analysis_date,
                    started_at=started_at.isoformat().replace("+00:00", "Z"),
                    execution_summary_path=str(summary_path),
                )
            )
        )
        bot_state["last_frame_preview"] = frame.to_dict(orient="records")
        save_bot_state(state_path, bot_state)

        print(frame.to_string(index=False))
        print(f"\nCycle {cycle} finished. Summary saved to {summary_path}")

        if args.max_cycles is not None and cycle >= args.max_cycles:
            break

        time.sleep(args.interval_seconds)

    return state_path


def main() -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args()
    config = load_workbench_config(args.config)
    ta_config = build_tradingagents_config(args, config)
    output_root = ensure_output_dir(config)
    selected_analysts = get_selected_analysts(args, config)

    if args.command == "account":
        settings = resolve_futures_settings(args, config)
        client = BinanceFuturesClient(network=settings.network, base_url=settings.base_url)
        frame = run_account(client)
        print(frame.to_string(index=False))
        return 0

    if args.command == "execute":
        selected_analysts = get_futures_selected_analysts(args, config)
        frame, summary_path = run_futures_execution(
            args=args,
            config=config,
            ta_config=ta_config,
            output_root=output_root,
            selected_analysts=selected_analysts,
        )
        print(frame.to_string(index=False))
        print(f"\nSaved Binance futures execution summary to {summary_path}")
        return 0

    if args.command == "bot":
        selected_analysts = get_futures_selected_analysts(args, config)
        state_path = run_futures_bot(
            args=args,
            config=config,
            ta_config=ta_config,
            output_root=output_root,
            selected_analysts=selected_analysts,
        )
        print(f"\nSaved Binance futures bot state to {state_path}")
        return 0

    if args.command == "news-feed":
        json_path, report_path = run_crypto_news_feed_report(
            ticker=args.ticker.strip().upper(),
            trade_date=args.date,
            limit=args.limit,
            config=config,
            output_root=output_root,
        )
        print(f"Saved curated crypto news feed JSON to {json_path}")
        print(f"Saved curated crypto news feed report to {report_path}")
        return 0

    raise ValueError(f"Unsupported command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
