"""Entry point: polls Finnhub, exposes Prometheus metrics, serves the portfolio UI.

Feature modules:
    config.py     environment-driven settings
    portfolio.py  holdings, quote cache, position metrics
    sparkline.py  24h price sparklines from Prometheus history
    trading.py    virtual cash, buy/sell, trade ledger  (Flask blueprint)
    ui.py         shared stylesheet and page header
"""

from __future__ import annotations

import logging
import threading
import time

import requests
from flask import Flask, redirect, render_template_string, request, url_for
from prometheus_client import start_http_server
from werkzeug.middleware.proxy_fix import ProxyFix

import config
import portfolio
import sparkline
import trading
import ui

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fang-stock-metrics")


def fetch_quote(ticker: str) -> dict[str, float]:
    """Fetch one quote from Finnhub. Raises on transport, HTTP or data errors."""
    response = requests.get(
        config.FINNHUB_QUOTE_URL,
        params={"symbol": ticker, "token": config.FINNHUB_API_KEY},
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    price = portfolio.num(payload.get("c"))
    if price == 0:
        # Finnhub answers 200 with an all-zero body for symbols it does not know,
        # so treat that as a failure instead of publishing a $0.00 price.
        raise ValueError(f"no quote data for {ticker} (unknown symbol?)")
    return {
        "price": price,
        "change": portfolio.num(payload.get("d")),
        "change_percent": portfolio.num(payload.get("dp")),
        "high": portfolio.num(payload.get("h")),
        "low": portfolio.num(payload.get("l")),
        "open": portfolio.num(payload.get("o")),
        "previous_close": portfolio.num(payload.get("pc")),
    }


def poll_once() -> None:
    for holding in portfolio.get_holdings():
        ticker = holding.symbol
        try:
            quote = fetch_quote(ticker)
            portfolio.record_quote(ticker, quote)
            log.info(
                "ticker=%s price=%.2f change=%.2f%%",
                ticker,
                quote["price"],
                quote["change_percent"],
            )
        except Exception:
            # One bad ticker must not stop the others or kill the loop. Positions keep
            # their last known price, so the portfolio total does not dip on a blip.
            portfolio.record_failure(ticker)
            log.exception("failed to fetch quote for ticker=%s", ticker)

    trading.refresh_metrics()


admin = Flask(__name__)

# Behind the ingress the app is mounted at /stocks, but nginx strips that prefix before
# forwarding. ProxyFix reads the X-Forwarded-Prefix header the ingress sets so url_for()
# still emits /stocks/buy rather than /buy. With no proxy in front the headers are
# absent and the app serves at / as normal.
admin.wsgi_app = ProxyFix(admin.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
admin.register_blueprint(trading.bp)


PAGE = (
    ui.HEAD
    + """
<h1>Portfolio</h1>
<p class="sub">Polling every {{ interval }}s &middot; paper trading with virtual cash</p>

<div class="totals">
  <div><span>Account value</span><strong>${{ '%.2f'|format(cash + total_value) }}</strong></div>
  <div><span>Cash</span><strong>${{ '%.2f'|format(cash) }}</strong></div>
  <div><span>Positions</span><strong>${{ '%.2f'|format(total_value) }}</strong></div>
  <div><span>Unrealised</span>
    <strong class="{{ 'up' if total_pnl >= 0 else 'down' }}">
      {{ '+' if total_pnl >= 0 else '' }}${{ '%.2f'|format(total_pnl) }}
    </strong>
  </div>
  <div><span>Realised</span>
    <strong class="{{ 'up' if realised >= 0 else 'down' }}">
      {{ '+' if realised >= 0 else '' }}${{ '%.2f'|format(realised) }}
    </strong>
  </div>
</div>

<div class="scroll">
<table>
  <tr>
    <th>Ticker</th><th>Price</th><th>24h</th><th>Day</th><th>Range</th>
    <th>Qty</th><th>Avg cost</th><th>Value</th><th>P&amp;L</th>
    <th>Trade</th><th></th>
  </tr>
  {% for row in rows %}
  <tr>
    <td class="sym">{{ row.symbol }}</td>
    <td>{% if row.price is none %}<span class="muted">&mdash;</span>
        {% else %}${{ '%.2f'|format(row.price) }}{% endif %}</td>
    <td>{{ row.spark }}</td>
    <td class="{{ 'up' if row.change_percent >= 0 else 'down' }}">
      {% if row.price is none %}<span class="muted">&mdash;</span>
      {% else %}{{ '+' if row.change_percent >= 0 else '' }}{{ '%.2f'|format(row.change_percent) }}%{% endif %}
    </td>
    <td class="muted">{% if row.price is none %}&mdash;
        {% else %}{{ '%.2f'|format(row.low) }}&ndash;{{ '%.2f'|format(row.high) }}{% endif %}</td>
    <td>{% if row.quantity %}{{ '%g'|format(row.quantity) }}{% else %}<span class="muted">&mdash;</span>{% endif %}</td>
    <td>{% if row.quantity %}${{ '%.2f'|format(row.cost_basis) }}{% else %}<span class="muted">&mdash;</span>{% endif %}</td>
    <td>{% if row.value is none %}<span class="muted">&mdash;</span>
        {% else %}${{ '%.2f'|format(row.value) }}{% endif %}</td>
    <td class="{{ 'up' if (row.pnl or 0) >= 0 else 'down' }}">
      {% if row.pnl is none %}<span class="muted">&mdash;</span>
      {% else %}{{ '+' if row.pnl >= 0 else '' }}${{ '%.2f'|format(row.pnl) }}{% endif %}
    </td>
    <td>
      <input form="buy-{{ row.symbol }}" name="quantity" placeholder="qty">
      <button class="buy" type="submit" form="buy-{{ row.symbol }}">Buy</button>
      <button class="sell" type="submit" form="sell-{{ row.symbol }}">Sell</button>
    </td>
    <td><button type="submit" form="del-{{ row.symbol }}">Remove</button></td>
  </tr>
  {% endfor %}
  {% if not rows %}
  <tr><td colspan="11" class="muted">Nothing tracked yet.</td></tr>
  {% endif %}
</table>
</div>

{#- A form cannot span table cells - browsers close it at the first </td>. The controls
    above are wired to these by id instead. Buy and Sell share one quantity box, so the
    Sell form mirrors its value via the same name on submit. -#}
{% for row in rows %}
<form id="buy-{{ row.symbol }}" method="post" action="{{ url_for('trading.buy_route') }}" hidden>
  <input type="hidden" name="symbol" value="{{ row.symbol }}">
</form>
<form id="sell-{{ row.symbol }}" method="post" action="{{ url_for('trading.sell_route') }}" hidden>
  <input type="hidden" name="symbol" value="{{ row.symbol }}">
  <input type="hidden" name="quantity" value="{{ '%g'|format(row.quantity) }}">
</form>
<form id="del-{{ row.symbol }}" method="post" action="{{ url_for('remove') }}" hidden>
  <input type="hidden" name="symbol" value="{{ row.symbol }}">
</form>
{% endfor %}

<form class="add" method="post" action="{{ url_for('add') }}">
  <label>Add ticker<input class="sym" name="symbol" placeholder="AAPL"></label>
  <button class="primary" type="submit">Add</button>
</form>

<footer>
  Buy uses the quantity box; Sell closes the whole position. Prices are the last poll,
  so fills are not live. Metrics on port {{ metrics_port }} at <code>/metrics</code>.
</footer>
"""
)


@admin.get("/")
def index():
    holdings = portfolio.get_holdings()
    quotes = portfolio.get_quotes()
    history = sparkline.get_history()

    rows = []
    total_value = total_cost = 0.0
    for holding in holdings:
        quote = quotes.get(holding.symbol)
        price = quote["price"] if quote else None
        value = price * holding.quantity if price is not None and holding.quantity > 0 else None
        cost = holding.cost_basis * holding.quantity if holding.quantity > 0 else None
        rows.append(
            {
                "symbol": holding.symbol,
                "quantity": holding.quantity,
                "cost_basis": holding.cost_basis,
                "price": price,
                "spark": sparkline.svg(history.get(holding.symbol, [])),
                "change_percent": quote["change_percent"] if quote else 0.0,
                "high": quote["high"] if quote else 0.0,
                "low": quote["low"] if quote else 0.0,
                "value": value,
                "pnl": None if value is None or cost is None else value - cost,
            }
        )
        if value is not None and cost is not None:
            total_value += value
            total_cost += cost

    return render_template_string(
        PAGE,
        title="Portfolio",
        message=request.args.get("msg"),
        metrics_path=f":{config.METRICS_PORT}/metrics",
        rows=rows,
        total_value=total_value,
        total_pnl=total_value - total_cost,
        cash=trading.get_cash(),
        realised=trading.get_realised_pnl(),
        interval=config.POLL_INTERVAL_SECONDS,
        metrics_port=config.METRICS_PORT,
    )


@admin.post("/add")
def add():
    return redirect(url_for("index", msg=portfolio.add(request.form.get("symbol", ""))))


@admin.post("/remove")
def remove():
    return redirect(url_for("index", msg=portfolio.remove(request.form.get("symbol", ""))))


def main() -> None:
    portfolio.load()
    trading.load()
    trading.refresh_metrics()

    start_http_server(config.METRICS_PORT)
    threading.Thread(
        target=lambda: admin.run(host="0.0.0.0", port=config.ADMIN_PORT, threaded=True),
        daemon=True,
    ).start()
    log.info(
        "metrics on :%d/metrics, portfolio UI on :%d, polling every %ds",
        config.METRICS_PORT,
        config.ADMIN_PORT,
        config.POLL_INTERVAL_SECONDS,
    )
    while True:
        poll_once()
        time.sleep(config.POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
