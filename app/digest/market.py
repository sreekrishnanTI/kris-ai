"""Stock market quote fetcher and fallback market news handler.

Modes:
- KRIS_DIGEST_MARKET="yahoo": Queries Yahoo Finance query1 chart API for Nifty 50, Sensex, and watchlists.
- KRIS_DIGEST_MARKET="off" (or on API failure): Falls back to financial news RSS headlines.

Mandatory Disclaimers:
- "Information only - not investment advice."
- Reports market time and notes whether markets may be closed.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, Optional

from app.digest.feeds import FeedFetcher
from app.digest.models import DigestItem, MarketIndex
from app.research.fetcher import SafeFetcher


# Canonical Indian index symbols for Yahoo Finance
NIFTY_SYMBOL = "^NSEI"
SENSEX_SYMBOL = "^BSESN"

NAME_MAP = {
    NIFTY_SYMBOL: "NIFTY 50",
    SENSEX_SYMBOL: "SENSEX",
}


class MarketFetcher:
    """Retrieves Indian index levels and watchlist data, with safe fallback to news RSS."""

    def __init__(
        self,
        mode: str = "off",
        fetcher: Optional[SafeFetcher] = None,
        feed_fetcher: Optional[FeedFetcher] = None,
    ) -> None:
        self.mode = (mode or "off").strip().lower()
        self.fetcher = fetcher or SafeFetcher(timeout=8.0, max_bytes=512 * 1024)
        self.feed_fetcher = feed_fetcher or FeedFetcher(self.fetcher)

    def fetch_market_section(
        self,
        watchlist: list[str],
        fallback_feed_urls: list[str],
        start_number: int = 1,
    ) -> tuple[list[MarketIndex], list[DigestItem], str]:
        """Fetch market indices or fallback news items.
        
        Returns:
            (indices, fallback_items, market_note)
        """
        if self.mode == "yahoo":
            try:
                indices, note = self._fetch_yahoo_market(watchlist)
                if indices:
                    return indices, [], note
            except Exception:
                pass

        # Fallback to financial news feeds
        fallback_items: list[DigestItem] = []
        cur_num = start_number
        for feed_url in fallback_feed_urls:
            try:
                items = self.feed_fetcher.fetch_feed(
                    feed_url.strip(),
                    section="market_news",
                    start_number=cur_num,
                    max_items=4,
                )
                fallback_items.extend(items)
                cur_num += len(items)
                if len(fallback_items) >= 4:
                    break
            except Exception:
                continue

        note = "Live market numbers off (showing market news)."
        return [], fallback_items, note

    def _fetch_yahoo_market(self, watchlist: list[str]) -> tuple[list[MarketIndex], str]:
        """Query Yahoo Finance chart API for Nifty 50, Sensex, and watchlist tickers."""
        symbols_to_fetch = [NIFTY_SYMBOL, SENSEX_SYMBOL]
        for w in watchlist:
            clean_w = w.strip().upper()
            if clean_w and clean_w not in symbols_to_fetch:
                symbols_to_fetch.append(clean_w)

        indices: list[MarketIndex] = []
        any_open = False
        latest_timestamp = 0

        for sym in symbols_to_fetch:
            idx = self._fetch_single_ticker(sym)
            if idx is not None:
                indices.append(idx)
                if idx.is_market_open:
                    any_open = True

        status_text = "Markets open" if any_open else "Markets closed / after hours"
        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        note = f"Data time: {now_str} ({status_text})."
        return indices, note

    def _fetch_single_ticker(self, symbol: str) -> Optional[MarketIndex]:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=1d"
        page = self.fetcher.get(url, headers={"Accept": "application/json"})
        try:
            data = json.loads(page.text())
            chart = data.get("chart", {})
            result = chart.get("result")
            if not result or not isinstance(result, list):
                return None

            meta = result[0].get("meta", {})
            regular_price = float(meta.get("regularMarketPrice", 0.0))
            chart_prev_close = float(meta.get("chartPreviousClose", regular_price))
            prev_close = float(meta.get("previousClose", chart_prev_close))

            change = regular_price - prev_close
            change_pct = (change / prev_close * 100.0) if prev_close else 0.0

            time_val = meta.get("regularMarketTime", 0)
            time_str = dt.datetime.fromtimestamp(time_val).strftime("%H:%M") if time_val else ""

            # Check market trading state if available
            market_state = meta.get("tradingPeriod", {}).get("regular", {}).get("end", 0)
            is_open = dt.datetime.now().timestamp() < market_state if market_state else False

            name = NAME_MAP.get(symbol, symbol)
            return MarketIndex(
                symbol=symbol,
                name=name,
                price=regular_price,
                change=change,
                change_percent=change_pct,
                market_time=time_str,
                is_market_open=is_open,
            )
        except (ValueError, KeyError, TypeError):
            return None
