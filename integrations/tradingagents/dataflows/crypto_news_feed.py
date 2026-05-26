from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
import xml.etree.ElementTree as ET

import requests
from dateutil.relativedelta import relativedelta


DEFAULT_CRYPTO_NEWS_SOURCES = [
    {"name": "CoinDesk", "url": "https://www.coindesk.com/arc/outboundfeeds/rss/", "tier": "media"},
    {"name": "Cointelegraph", "url": "https://cointelegraph.com/rss", "tier": "media"},
    {"name": "Decrypt", "url": "https://decrypt.co/feed", "tier": "media"},
    {"name": "The Defiant", "url": "https://thedefiant.io/feed", "tier": "media"},
]

DEFAULT_EVENT_RULES = [
    {"tag": "listing", "weight": 1.6, "keywords": ["listing", "lists", "launchpool", "roadmap", "perpetual listing", "trading support"]},
    {"tag": "etf", "weight": 1.5, "keywords": ["etf", "sec approval", "spot etf", "options approval"]},
    {"tag": "partnership", "weight": 0.8, "keywords": ["partnership", "integrates", "integration", "collaboration", "alliance"]},
    {"tag": "funding", "weight": 0.9, "keywords": ["raises", "funding", "series a", "series b", "investment round", "backed by"]},
    {"tag": "mainnet", "weight": 1.0, "keywords": ["mainnet", "testnet", "upgrade", "fork", "launches", "goes live"]},
    {"tag": "unlock", "weight": -1.3, "keywords": ["token unlock", "vesting", "unlock schedule", "cliff"]},
    {"tag": "exploit", "weight": -2.0, "keywords": ["hack", "exploit", "breach", "drain", "stolen", "attack"]},
    {"tag": "regulation", "weight": -1.1, "keywords": ["lawsuit", "ban", "probe", "investigation", "charges", "delisting"]},
    {"tag": "liquidation", "weight": -0.9, "keywords": ["liquidation", "liquidations", "flush", "cascade", "wipeout"]},
    {"tag": "institutional", "weight": 0.9, "keywords": ["inflow", "accumulation", "fund buys", "institutional demand", "whales pull"]},
]

DEFAULT_TICKER_ALIASES = {
    "BTC-USD": ["btc", "bitcoin"],
    "ETH-USD": ["eth", "ethereum"],
    "SOL-USD": ["sol", "solana"],
    "BNB-USD": ["bnb", "binance coin"],
    "XRP-USD": ["xrp", "ripple"],
}


@dataclass(slots=True)
class CryptoNewsItem:
    source: str
    source_tier: str
    title: str
    summary: str
    link: str
    published_at: str | None
    matched_ticker: bool
    matched_keywords: list[str]
    tags: list[str]
    score: float
    dedupe_key: str


def _normalize_title(title: str) -> str:
    lowered = title.lower()
    lowered = re.sub(r"\s+", " ", lowered)
    lowered = re.sub(r"[^a-z0-9\s]", "", lowered)
    return lowered.strip()


def _hash_key(title: str, link: str) -> str:
    base = f"{_normalize_title(title)}|{link.strip().lower()}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def _parse_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).replace(tzinfo=None)
    except Exception:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            return None


def _resolve_aliases(ticker: str, config: dict[str, Any] | None = None) -> list[str]:
    overrides = ((config or {}).get("crypto_news_feed") or {}).get("ticker_aliases", {})
    aliases = dict(DEFAULT_TICKER_ALIASES)
    aliases.update(overrides)
    normalized = ticker.strip().upper()
    if normalized in aliases:
        return [item.lower() for item in aliases[normalized]]
    base = normalized.split("-", 1)[0].lower()
    return [base]


def _fetch_source_items(source: dict[str, Any]) -> list[CryptoNewsItem]:
    try:
        response = requests.get(
            source["url"],
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (TradingAgents Crypto Feed)"},
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except Exception:
        return []

    items: list[CryptoNewsItem] = []
    for raw_item in root.findall(".//item"):
        title = (raw_item.findtext("title") or "").strip()
        if not title:
            continue
        summary = (raw_item.findtext("description") or "").strip()
        link = (raw_item.findtext("link") or "").strip()
        published = _parse_datetime(raw_item.findtext("pubDate"))
        items.append(
            CryptoNewsItem(
                source=source["name"],
                source_tier=source.get("tier", "media"),
                title=title,
                summary=summary,
                link=link,
                published_at=published.isoformat() if published else None,
                matched_ticker=False,
                matched_keywords=[],
                tags=[],
                score=0.0,
                dedupe_key=_hash_key(title, link),
            )
        )
    return items


def _match_keywords(text: str, keywords: list[str]) -> list[str]:
    lowered = text.lower()
    return [keyword for keyword in keywords if keyword in lowered]


def _classify_article(
    item: CryptoNewsItem,
    ticker_aliases: list[str],
    event_rules: list[dict[str, Any]],
) -> CryptoNewsItem:
    haystack = f"{item.title} {item.summary}".lower()
    matched_keywords = _match_keywords(haystack, ticker_aliases)
    tags: list[str] = []
    score = 0.0
    for rule in event_rules:
        if any(keyword in haystack for keyword in rule.get("keywords", [])):
            tags.append(str(rule["tag"]))
            score += float(rule["weight"])
    if matched_keywords:
        score *= 1.15
    return CryptoNewsItem(
        source=item.source,
        source_tier=item.source_tier,
        title=item.title,
        summary=item.summary,
        link=item.link,
        published_at=item.published_at,
        matched_ticker=bool(matched_keywords),
        matched_keywords=matched_keywords,
        tags=tags,
        score=round(score, 4),
        dedupe_key=item.dedupe_key,
    )


def _dedupe_and_sort(items: list[CryptoNewsItem]) -> list[CryptoNewsItem]:
    deduped: dict[str, CryptoNewsItem] = {}
    for item in items:
        existing = deduped.get(item.dedupe_key)
        if existing is None:
            deduped[item.dedupe_key] = item
            continue
        existing_dt = _parse_datetime(existing.published_at)
        current_dt = _parse_datetime(item.published_at)
        if current_dt and (existing_dt is None or current_dt > existing_dt):
            deduped[item.dedupe_key] = item

    def sort_key(item: CryptoNewsItem) -> tuple[Any, ...]:
        published = _parse_datetime(item.published_at) or datetime.min
        return (
            item.matched_ticker,
            abs(item.score),
            published,
        )

    return sorted(deduped.values(), key=sort_key, reverse=True)


def build_crypto_news_feed(
    *,
    ticker: str,
    start_date: str,
    end_date: str,
    config: dict[str, Any] | None = None,
    limit: int = 20,
    include_global: bool = True,
) -> dict[str, Any]:
    feed_config = (config or {}).get("crypto_news_feed", {})
    sources = feed_config.get("sources", DEFAULT_CRYPTO_NEWS_SOURCES)
    event_rules = feed_config.get("event_rules", DEFAULT_EVENT_RULES)
    start_dt = datetime.strptime(start_date, "%Y-%m-%d")
    end_dt = datetime.strptime(end_date, "%Y-%m-%d") + relativedelta(days=1)
    aliases = _resolve_aliases(ticker, config)

    raw_items: list[CryptoNewsItem] = []
    for source in sources:
        raw_items.extend(_fetch_source_items(source))

    classified: list[CryptoNewsItem] = []
    for item in raw_items:
        published = _parse_datetime(item.published_at)
        if published and not (start_dt <= published <= end_dt):
            continue
        processed = _classify_article(item, aliases, event_rules)
        if processed.matched_ticker or include_global:
            classified.append(processed)

    ranked = _dedupe_and_sort(classified)
    ticker_items = [item for item in ranked if item.matched_ticker][:limit]
    global_items = [item for item in ranked if not item.matched_ticker][:limit]
    selected = ticker_items + global_items[: max(0, limit - len(ticker_items))]

    tag_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    for item in selected:
        source_counts[item.source] = source_counts.get(item.source, 0) + 1
        for tag in item.tags:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1

    total_score = round(sum(item.score for item in selected), 4)
    matched_score = round(sum(item.score for item in ticker_items), 4)

    return {
        "ticker": ticker,
        "start_date": start_date,
        "end_date": end_date,
        "aliases": aliases,
        "total_score": total_score,
        "matched_score": matched_score,
        "items": [asdict(item) for item in selected],
        "ticker_items": [asdict(item) for item in ticker_items],
        "global_items": [asdict(item) for item in global_items[:limit]],
        "tag_counts": tag_counts,
        "source_counts": source_counts,
        "source_whitelist": [dict(source) for source in sources],
    }


def render_crypto_news_digest(feed: dict[str, Any], max_items: int = 12) -> str:
    lines = [
        f"# {feed['ticker']} Crypto News Feed",
        f"- Window: `{feed['start_date']} -> {feed['end_date']}`",
        f"- Total Score: `{feed['total_score']}`",
        f"- Matched Score: `{feed['matched_score']}`",
        f"- Sources: `{', '.join(sorted(feed.get('source_counts', {}).keys()))}`",
        "",
        "## Tag Counts",
    ]
    if feed.get("tag_counts"):
        for tag, count in sorted(feed["tag_counts"].items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"- `{tag}`: `{count}`")
    else:
        lines.append("- None")

    lines.append("")
    lines.append("## Articles")
    for item in feed.get("items", [])[:max_items]:
        tags = ", ".join(item.get("tags", [])) or "none"
        matched = "ticker" if item.get("matched_ticker") else "global"
        lines.extend(
            [
                f"### {item['title']}",
                f"- Source: `{item['source']}`",
                f"- Scope: `{matched}`",
                f"- Score: `{item['score']}`",
                f"- Tags: `{tags}`",
                f"- Link: {item['link'] or 'N/A'}",
                item.get("summary", ""),
                "",
            ]
        )
    return "\n".join(lines).strip() + "\n"


def feed_to_json(feed: dict[str, Any]) -> str:
    return json.dumps(feed, ensure_ascii=False, indent=2)
