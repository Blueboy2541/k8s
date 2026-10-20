"""Environment-driven configuration shared by every module."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_TICKERS = ["AMZN", "GOOGL", "META", "NFLX", "ORCL"]

TICKERS_FILE = Path(os.environ.get("TICKERS_FILE", "tickers.json"))
# Kept beside the ticker list so both land on the same PersistentVolume.
TRADING_FILE = Path(os.environ.get("TRADING_FILE", str(TICKERS_FILE.with_name("trading.json"))))

POLL_INTERVAL_SECONDS = int(os.environ.get("POLL_INTERVAL_SECONDS", "60"))
METRICS_PORT = int(os.environ.get("METRICS_PORT", "8000"))
ADMIN_PORT = int(os.environ.get("ADMIN_PORT", "8080"))

# Opening balance for the paper-trading account, used only on first run.
STARTING_CASH = float(os.environ.get("STARTING_CASH", "100000"))

FINNHUB_API_KEY = os.environ["FINNHUB_API_KEY"]
FINNHUB_QUOTE_URL = "https://finnhub.io/api/v1/quote"

# Source of the 24h sparklines. Prometheus runs under the /prometheus path prefix.
PROMETHEUS_URL = os.environ.get(
    "PROMETHEUS_URL", "http://prometheus.monitoring.svc:9090/prometheus"
).rstrip("/")

# Keep the on-disk trade ledger bounded. Realised P&L is tracked separately, so
# truncating history never loses money accounting.
MAX_TRADE_HISTORY = 500
