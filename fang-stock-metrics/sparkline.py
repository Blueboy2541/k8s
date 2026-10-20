"""24h price sparklines for the portfolio table, drawn from Prometheus history.

The app only keeps the latest quote in memory, but Prometheus already scrapes every
price, so history comes from there rather than from a second store. Everything here is
best effort: if Prometheus is slow or down the page renders without sparklines.
"""

from __future__ import annotations

import logging
import threading
import time

import requests
from markupsafe import Markup

import config

log = logging.getLogger("fang-stock-metrics")

WINDOW_SECONDS = 24 * 3600
STEP_SECONDS = 15 * 60
# Page loads within this window reuse one Prometheus query. Prices only move once per
# poll anyway, so refreshing faster would not show anything new.
CACHE_SECONDS = 60

WIDTH, HEIGHT, PAD = 96, 24, 2

_lock = threading.Lock()
_cache: dict[str, list[tuple[float, float]]] = {}
_fetched_at = 0.0


def _fetch() -> dict[str, list[tuple[float, float]]]:
    end = time.time()
    response = requests.get(
        f"{config.PROMETHEUS_URL}/api/v1/query_range",
        params={
            "query": "fang_stock_price_usd",
            "start": end - WINDOW_SECONDS,
            "end": end,
            "step": STEP_SECONDS,
        },
        # Short on purpose: this runs while the user waits for the page.
        timeout=2,
    )
    response.raise_for_status()
    history = {}
    for series in response.json()["data"]["result"]:
        ticker = series["metric"].get("ticker")
        if ticker:
            history[ticker] = [(float(ts), float(value)) for ts, value in series["values"]]
    return history


def get_history() -> dict[str, list[tuple[float, float]]]:
    global _cache, _fetched_at
    with _lock:
        if time.time() - _fetched_at < CACHE_SECONDS:
            return _cache
        try:
            _cache = _fetch()
        except Exception as exc:
            # Keep serving the last good history; a blip should not blank every chart.
            log.warning("sparkline history unavailable: %s", exc)
        # Stamp failures too, so a dead Prometheus costs one timeout a minute rather
        # than one per page load.
        _fetched_at = time.time()
        return _cache


def svg(samples: list[tuple[float, float]]) -> Markup:
    """Render (timestamp, price) samples as an inline SVG polyline, green if up, red if down.

    X is placed by timestamp across the full 24h window, so a ticker added an hour ago
    draws only at the right edge instead of being stretched to look like a full day.
    """
    if len(samples) < 2:
        return Markup("")
    values = [v for _, v in samples]
    low, high = min(values), max(values)
    # A flat line (market closed, or a ticker that never moved) would divide by zero.
    spread = (high - low) or 1.0
    end = time.time()
    start = end - WINDOW_SECONDS
    points = " ".join(
        f"{PAD + max(0.0, ts - start) / WINDOW_SECONDS * (WIDTH - 2 * PAD):.1f},"
        f"{HEIGHT - PAD - (v - low) / spread * (HEIGHT - 2 * PAD):.1f}"
        for ts, v in samples
    )
    trend = "up" if values[-1] >= values[0] else "down"
    change = (values[-1] - values[0]) / values[0] * 100 if values[0] else 0.0
    return Markup(
        f'<svg class="spark {trend}" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" '
        f'height="{HEIGHT}" role="img" aria-label="24h {change:+.2f}%">'
        f"<title>24h {change:+.2f}% ({low:.2f}&ndash;{high:.2f})</title>"
        f'<polyline points="{points}"/></svg>'
    )
