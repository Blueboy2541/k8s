"""Holdings, quote cache, and the Prometheus metrics describing them.

This module owns all mutable position state. Trading logic lives in trading.py and
calls apply_buy/apply_sell here rather than touching holdings directly, so there is
exactly one place that can change a position.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass

from prometheus_client import Gauge

import config

log = logging.getLogger("fang-stock-metrics.portfolio")

# Ticker symbols: uppercase, may contain digits, dots or dashes (e.g. BRK.B, RDS-A).
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


@dataclass
class Holding:
    """A tracked ticker, optionally with a position attached.

    quantity of 0 means watchlist-only: the price is still polled, but no position
    metrics are exported for it.
    """

    symbol: str
    quantity: float = 0.0
    cost_basis: float = 0.0  # average price paid per share


# --- Quote metrics: one call to /quote fills all of these ------------------------

stock_price = Gauge("fang_stock_price_usd", "Latest price in USD", ["ticker"])
stock_change = Gauge("fang_stock_change_usd", "Change in USD since previous close", ["ticker"])
stock_change_percent = Gauge(
    "fang_stock_change_percent", "Percent change since previous close", ["ticker"]
)
stock_day_high = Gauge("fang_stock_day_high_usd", "Day high", ["ticker"])
stock_day_low = Gauge("fang_stock_day_low_usd", "Day low", ["ticker"])
stock_open = Gauge("fang_stock_open_usd", "Opening price", ["ticker"])
stock_previous_close = Gauge("fang_stock_previous_close_usd", "Previous close", ["ticker"])

# --- Position metrics: only exported for holdings with quantity > 0 --------------

position_quantity = Gauge("fang_position_quantity", "Shares held", ["ticker"])
position_value = Gauge("fang_position_value_usd", "Market value of the position", ["ticker"])
position_cost = Gauge("fang_position_cost_usd", "Total paid for the position", ["ticker"])
position_pnl = Gauge("fang_position_pnl_usd", "Unrealised P&L in USD", ["ticker"])
position_pnl_percent = Gauge(
    "fang_position_pnl_percent", "Unrealised P&L as a percent of cost", ["ticker"]
)

# --- Aggregate and health metrics ------------------------------------------------

portfolio_value = Gauge("fang_portfolio_value_usd", "Market value of all positions")
portfolio_cost = Gauge("fang_portfolio_cost_usd", "Total paid for all positions")
portfolio_pnl = Gauge("fang_portfolio_pnl_usd", "Unrealised P&L across all positions")
scrape_errors = Gauge(
    "fang_stock_scrape_errors_total", "Consecutive failed price fetches", ["ticker"]
)
tracked_tickers = Gauge("fang_tracked_tickers", "Number of tickers being polled")

QUOTE_METRICS = (
    stock_price,
    stock_change,
    stock_change_percent,
    stock_day_high,
    stock_day_low,
    stock_open,
    stock_previous_close,
    scrape_errors,
)
POSITION_METRICS = (
    position_quantity,
    position_value,
    position_cost,
    position_pnl,
    position_pnl_percent,
)

# Holdings and quotes are read by the Flask threads and written by the polling loop,
# so every access goes through this lock.
_lock = threading.RLock()
_holdings: list[Holding] = []
_last_quotes: dict[str, dict[str, float]] = {}


# --- Small shared helpers --------------------------------------------------------


def normalize(symbol: str) -> str:
    """Canonical form of a ticker symbol: trimmed and uppercased."""
    return symbol.strip().upper()


def num(value: object) -> float:
    """Finnhub returns null for some fields outside market hours."""
    return float(value) if isinstance(value, (int, float)) else 0.0


def parse_amount(raw: str, field: str) -> float:
    """Parse a non-negative number from a form field. Blank means zero."""
    text = (raw or "").strip()
    if not text:
        return 0.0
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{field} must be a number.")
    if value < 0:
        raise ValueError(f"{field} cannot be negative.")
    return value


# --- Persistence -----------------------------------------------------------------


def _parse_holding(item: object) -> Holding | None:
    """Accept either a bare symbol string (the original format) or a holding dict."""
    if isinstance(item, str):
        symbol = normalize(item)
        return Holding(symbol) if TICKER_RE.match(symbol) else None
    if isinstance(item, dict):
        symbol = normalize(str(item.get("symbol", "")))
        if not TICKER_RE.match(symbol):
            return None
        return Holding(symbol, num(item.get("quantity")), num(item.get("cost_basis")))
    return None


def _read_file() -> list[Holding] | None:
    try:
        raw = json.loads(config.TICKERS_FILE.read_text())
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        log.exception("could not read %s, falling back to defaults", config.TICKERS_FILE)
        return None
    if not isinstance(raw, list):
        log.error("%s does not contain a JSON list, ignoring it", config.TICKERS_FILE)
        return None
    return [h for h in (_parse_holding(i) for i in raw) if h is not None]


def _write_file() -> None:
    """Persist holdings. Caller must hold the lock."""
    config.TICKERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = [
        {"symbol": h.symbol, "quantity": h.quantity, "cost_basis": h.cost_basis}
        for h in _holdings
    ]
    tmp = config.TICKERS_FILE.with_name(config.TICKERS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.replace(tmp, config.TICKERS_FILE)


def load() -> None:
    """Populate holdings at startup, seeding the file on first run."""
    global _holdings
    stored = _read_file()
    with _lock:
        if stored is None:
            _holdings = [Holding(s) for s in config.DEFAULT_TICKERS]
            _write_file()
            log.info("seeded %s with defaults", config.TICKERS_FILE)
        else:
            _holdings = stored
            log.info("loaded %d holding(s) from %s", len(_holdings), config.TICKERS_FILE)
        tracked_tickers.set(len(_holdings))


# --- Reads -----------------------------------------------------------------------


def get_holdings() -> list[Holding]:
    """Snapshot of current holdings, safe to iterate outside the lock."""
    with _lock:
        return [Holding(h.symbol, h.quantity, h.cost_basis) for h in _holdings]


def get_quotes() -> dict[str, dict[str, float]]:
    with _lock:
        return dict(_last_quotes)


def get_price(symbol: str) -> float | None:
    """Last known price, or None if this ticker has never been polled."""
    with _lock:
        quote = _last_quotes.get(symbol)
    return quote["price"] if quote else None


def _find(symbol: str) -> Holding | None:
    return next((h for h in _holdings if h.symbol == symbol), None)


def is_tracked(symbol: str) -> bool:
    with _lock:
        return _find(symbol) is not None


# --- Quote recording -------------------------------------------------------------


def record_quote(ticker: str, quote: dict[str, float]) -> None:
    stock_price.labels(ticker=ticker).set(quote["price"])
    stock_change.labels(ticker=ticker).set(quote["change"])
    stock_change_percent.labels(ticker=ticker).set(quote["change_percent"])
    stock_day_high.labels(ticker=ticker).set(quote["high"])
    stock_day_low.labels(ticker=ticker).set(quote["low"])
    stock_open.labels(ticker=ticker).set(quote["open"])
    stock_previous_close.labels(ticker=ticker).set(quote["previous_close"])
    scrape_errors.labels(ticker=ticker).set(0)
    with _lock:
        _last_quotes[ticker] = quote


def record_failure(ticker: str) -> None:
    scrape_errors.labels(ticker=ticker).inc()


def refresh_position_metrics() -> tuple[float, float]:
    """Recompute position and portfolio gauges. Returns (market_value, cost)."""
    total_value = total_cost = 0.0
    for holding in get_holdings():
        price = get_price(holding.symbol)
        if price is None or holding.quantity <= 0:
            continue
        value = price * holding.quantity
        cost = holding.cost_basis * holding.quantity
        position_quantity.labels(ticker=holding.symbol).set(holding.quantity)
        position_value.labels(ticker=holding.symbol).set(value)
        position_cost.labels(ticker=holding.symbol).set(cost)
        position_pnl.labels(ticker=holding.symbol).set(value - cost)
        if cost > 0:
            position_pnl_percent.labels(ticker=holding.symbol).set((value - cost) / cost * 100)
        total_value += value
        total_cost += cost

    portfolio_value.set(total_value)
    portfolio_cost.set(total_cost)
    portfolio_pnl.set(total_value - total_cost)
    return total_value, total_cost


def _clear_position_metrics(symbol: str) -> None:
    for metric in POSITION_METRICS:
        try:
            metric.remove(symbol)
        except KeyError:
            pass


# --- Mutations -------------------------------------------------------------------


def add(raw_symbol: str) -> str:
    """Add a ticker to the watchlist. Returns a message for the web UI."""
    symbol = normalize(raw_symbol)
    if not TICKER_RE.match(symbol):
        return f"'{raw_symbol.strip()}' is not a valid ticker symbol."
    with _lock:
        if _find(symbol) is not None:
            return f"{symbol} is already tracked."
        _holdings.append(Holding(symbol))
        _holdings.sort(key=lambda h: h.symbol)
        _write_file()
        tracked_tickers.set(len(_holdings))
    log.info("added ticker %s", symbol)
    return f"Added {symbol} - it will be priced on the next poll."


def remove(raw_symbol: str) -> str:
    """Remove a ticker and drop its exported metrics."""
    symbol = normalize(raw_symbol)
    with _lock:
        holding = _find(symbol)
        if holding is None:
            return f"{symbol} is not tracked."
        if holding.quantity > 0:
            return f"Cannot remove {symbol} while holding {holding.quantity:g} shares - sell first."
        _holdings.remove(holding)
        _last_quotes.pop(symbol, None)
        _write_file()
        tracked_tickers.set(len(_holdings))

    for metric in QUOTE_METRICS:
        try:
            metric.remove(symbol)
        except KeyError:
            pass
    _clear_position_metrics(symbol)
    log.info("removed ticker %s", symbol)
    return f"Removed {symbol}."


def clear_positions() -> None:
    """Zero every position, keeping the tickers on the watchlist."""
    with _lock:
        symbols = [h.symbol for h in _holdings if h.quantity > 0]
        for holding in _holdings:
            holding.quantity = 0.0
            holding.cost_basis = 0.0
        _write_file()
    for symbol in symbols:
        _clear_position_metrics(symbol)


def apply_buy(symbol: str, quantity: float, price: float) -> None:
    """Increase a position, rolling the cost basis into a weighted average."""
    with _lock:
        holding = _find(symbol)
        if holding is None:
            raise ValueError(f"{symbol} is not tracked.")
        new_quantity = holding.quantity + quantity
        holding.cost_basis = (
            holding.cost_basis * holding.quantity + price * quantity
        ) / new_quantity
        holding.quantity = new_quantity
        _write_file()


def apply_sell(symbol: str, quantity: float, price: float) -> float:
    """Reduce a position and return the realised P&L.

    Average-cost accounting: the cost basis per share is unchanged by a partial sale,
    so realised P&L is simply (price - cost_basis) * quantity.
    """
    with _lock:
        holding = _find(symbol)
        if holding is None:
            raise ValueError(f"{symbol} is not tracked.")
        if quantity > holding.quantity:
            raise ValueError(
                f"Cannot sell {quantity:g} shares of {symbol} - only {holding.quantity:g} held."
            )
        realised = (price - holding.cost_basis) * quantity
        holding.quantity -= quantity
        if holding.quantity == 0:
            holding.cost_basis = 0.0
        _write_file()

    if holding.quantity == 0:
        _clear_position_metrics(symbol)
    return realised
