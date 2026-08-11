"""Paper trading: a virtual cash balance, buy/sell execution, and a trade ledger.

Positions themselves live in portfolio.py - this module only decides whether a trade
is allowed, moves the cash, and records what happened.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from flask import Blueprint, redirect, render_template_string, request, url_for
from prometheus_client import Gauge

import config
import portfolio
import ui

log = logging.getLogger("fang-stock-metrics.trading")

bp = Blueprint("trading", __name__)


@dataclass
class Trade:
    timestamp: str
    side: str  # BUY or SELL
    symbol: str
    quantity: float
    price: float
    total: float
    realised: float  # 0.0 for buys


cash_usd = Gauge("fang_cash_usd", "Uninvested virtual cash")
realised_pnl_usd = Gauge("fang_realised_pnl_usd", "Cumulative realised P&L from closed trades")
account_value_usd = Gauge("fang_account_value_usd", "Cash plus market value of all positions")
trades_total = Gauge("fang_trades_total", "Number of trades in the ledger")

# Guards cash, realised P&L and the ledger. Always acquired BEFORE portfolio's lock -
# portfolio never reaches back into this module, so that ordering cannot deadlock.
_lock = threading.RLock()
_cash: float = config.STARTING_CASH
_realised_pnl: float = 0.0
_trades: list[Trade] = []


# --- Persistence -----------------------------------------------------------------


def _write_file() -> None:
    """Persist the account. Caller must hold the lock."""
    config.TRADING_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "cash": _cash,
        "realised_pnl": _realised_pnl,
        "trades": [asdict(t) for t in _trades[-config.MAX_TRADE_HISTORY :]],
    }
    tmp = config.TRADING_FILE.with_name(config.TRADING_FILE.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.replace(tmp, config.TRADING_FILE)


def load() -> None:
    """Restore the account at startup, seeding a fresh one on first run."""
    global _cash, _realised_pnl, _trades
    try:
        raw = json.loads(config.TRADING_FILE.read_text())
    except FileNotFoundError:
        raw = None
    except (OSError, json.JSONDecodeError):
        log.exception("could not read %s, starting a fresh account", config.TRADING_FILE)
        raw = None

    with _lock:
        if not isinstance(raw, dict):
            _cash = config.STARTING_CASH
            _realised_pnl = 0.0
            _trades = []
            _write_file()
            log.info("opened a new paper account with $%.2f", _cash)
        else:
            _cash = portfolio.num(raw.get("cash"))
            _realised_pnl = portfolio.num(raw.get("realised_pnl"))
            _trades = [
                Trade(**t)
                for t in raw.get("trades", [])
                if isinstance(t, dict) and set(t) >= set(Trade.__annotations__)
            ]
            log.info("loaded account: cash=$%.2f trades=%d", _cash, len(_trades))


# --- Reads -----------------------------------------------------------------------


def get_cash() -> float:
    with _lock:
        return _cash


def get_realised_pnl() -> float:
    with _lock:
        return _realised_pnl


def get_trades() -> list[Trade]:
    """Most recent first."""
    with _lock:
        return list(reversed(_trades))


def refresh_metrics() -> None:
    """Recompute every gauge this module and portfolio.py own."""
    market_value, _ = portfolio.refresh_position_metrics()
    with _lock:
        cash_usd.set(_cash)
        realised_pnl_usd.set(_realised_pnl)
        trades_total.set(len(_trades))
        account_value_usd.set(_cash + market_value)


# --- Execution -------------------------------------------------------------------


def _record(side: str, symbol: str, quantity: float, price: float, realised: float) -> None:
    """Append to the ledger and persist. Caller must hold the lock."""
    _trades.append(
        Trade(
            timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            side=side,
            symbol=symbol,
            quantity=quantity,
            price=price,
            total=quantity * price,
            realised=realised,
        )
    )
    del _trades[: max(0, len(_trades) - config.MAX_TRADE_HISTORY)]
    _write_file()


def _validate(raw_symbol: str, raw_quantity: str) -> tuple[str, float, float] | str:
    """Shared checks for buy and sell. Returns (symbol, quantity, price) or an error."""
    symbol = portfolio.normalize(raw_symbol)
    try:
        quantity = portfolio.parse_amount(raw_quantity, "Quantity")
    except ValueError as exc:
        return str(exc)
    if quantity <= 0:
        return "Quantity must be greater than zero."
    if not portfolio.is_tracked(symbol):
        return f"{symbol} is not tracked - add it first."
    price = portfolio.get_price(symbol)
    if price is None:
        return f"No price for {symbol} yet - wait for the next poll."
    return symbol, quantity, price


def buy(raw_symbol: str, raw_quantity: str) -> str:
    global _cash
    checked = _validate(raw_symbol, raw_quantity)
    if isinstance(checked, str):
        return checked
    symbol, quantity, price = checked

    with _lock:
        total = quantity * price
        if total > _cash:
            return f"Not enough cash: need ${total:,.2f}, have ${_cash:,.2f}."
        portfolio.apply_buy(symbol, quantity, price)
        _cash -= total
        _record("BUY", symbol, quantity, price, 0.0)

    refresh_metrics()
    log.info("BUY %g %s @ %.2f", quantity, symbol, price)
    return f"Bought {quantity:g} {symbol} at ${price:,.2f} (${quantity * price:,.2f})."


def sell(raw_symbol: str, raw_quantity: str) -> str:
    global _cash, _realised_pnl
    checked = _validate(raw_symbol, raw_quantity)
    if isinstance(checked, str):
        return checked
    symbol, quantity, price = checked

    with _lock:
        try:
            realised = portfolio.apply_sell(symbol, quantity, price)
        except ValueError as exc:
            return str(exc)
        _cash += quantity * price
        _realised_pnl += realised
        _record("SELL", symbol, quantity, price, realised)

    refresh_metrics()
    log.info("SELL %g %s @ %.2f realised=%.2f", quantity, symbol, price, realised)
    sign = "+" if realised >= 0 else ""
    return f"Sold {quantity:g} {symbol} at ${price:,.2f} ({sign}${realised:,.2f} realised)."


def reset() -> str:
    """Liquidate everything and start over with the opening balance."""
    global _cash, _realised_pnl, _trades
    with _lock:
        portfolio.clear_positions()
        _cash = config.STARTING_CASH
        _realised_pnl = 0.0
        _trades = []
        _write_file()
    refresh_metrics()
    log.info("account reset to $%.2f", config.STARTING_CASH)
    return f"Account reset. Cash is back to ${config.STARTING_CASH:,.2f} and positions cleared."


# --- Routes ----------------------------------------------------------------------


@bp.post("/buy")
def buy_route():
    message = buy(request.form.get("symbol", ""), request.form.get("quantity", ""))
    return redirect(url_for("index", msg=message))


@bp.post("/sell")
def sell_route():
    message = sell(request.form.get("symbol", ""), request.form.get("quantity", ""))
    return redirect(url_for("index", msg=message))


@bp.post("/reset")
def reset_route():
    return redirect(url_for("trading.history", msg=reset()))


HISTORY_PAGE = (
    ui.HEAD
    + """
<h1>Trade history</h1>
<p class="sub">Most recent first &middot; last {{ limit }} trades kept &middot; stored in {{ store }}</p>

<div class="totals">
  <div><span>Cash</span><strong>${{ '%.2f'|format(cash) }}</strong></div>
  <div><span>Realised P&amp;L</span>
    <strong class="{{ 'up' if realised >= 0 else 'down' }}">
      {{ '+' if realised >= 0 else '' }}${{ '%.2f'|format(realised) }}
    </strong>
  </div>
  <div><span>Trades</span><strong>{{ trades|length }}</strong></div>
</div>

<div class="scroll">
<table>
  <tr>
    <th>When (UTC)</th><th>Side</th><th>Ticker</th><th>Qty</th>
    <th>Price</th><th>Total</th><th>Realised</th>
  </tr>
  {% for t in trades %}
  <tr>
    <td class="muted">{{ t.timestamp.replace('T', ' ').replace('+00:00', '') }}</td>
    <td class="{{ 'up' if t.side == 'BUY' else 'down' }}">{{ t.side }}</td>
    <td class="sym">{{ t.symbol }}</td>
    <td>{{ '%g'|format(t.quantity) }}</td>
    <td>${{ '%.2f'|format(t.price) }}</td>
    <td>${{ '%.2f'|format(t.total) }}</td>
    <td class="{{ '' if t.side == 'BUY' else ('up' if t.realised >= 0 else 'down') }}">
      {% if t.side == 'BUY' %}<span class="muted">&mdash;</span>
      {% else %}{{ '+' if t.realised >= 0 else '' }}${{ '%.2f'|format(t.realised) }}{% endif %}
    </td>
  </tr>
  {% endfor %}
  {% if not trades %}
  <tr><td colspan="7" class="muted">No trades yet.</td></tr>
  {% endif %}
</table>
</div>

<form method="post" action="{{ url_for('trading.reset_route') }}">
  <button class="danger" type="submit">Reset account</button>
</form>
<footer>Resetting clears every position and returns cash to the opening balance.</footer>
"""
)


@bp.get("/trades")
def history():
    return render_template_string(
        HISTORY_PAGE,
        title="Trade history",
        message=request.args.get("msg"),
        metrics_path=f":{config.METRICS_PORT}/metrics",
        trades=get_trades(),
        cash=get_cash(),
        realised=get_realised_pnl(),
        limit=config.MAX_TRADE_HISTORY,
        store=config.TRADING_FILE,
    )
