"""Configuration for Polymarket copy-trade paper bot."""
import os
from pathlib import Path

# Target trader
TARGET_ADDRESS = "0x63ce342161250d705dc0b16df89036c8e5f9ba9a"
TARGET_USERNAME = "0x8dxd"

# Our paper trading bankroll
OUR_BANKROLL = 1000.0  # USD

# Polling
POLL_INTERVAL_SECONDS = 3  # How often to check for new trades

# APIs (no auth needed for reading)
DATA_API = "https://data-api.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# Database
DB_DIR = Path(__file__).parent / "data"
DB_PATH = DB_DIR / "paper_trades.db"

# Sizing
# Fixed scale factor based on target's estimated peak bankroll (~$25K).
# This avoids the dynamic approach which over-sizes when target is lightly
# deployed, then runs out of cash when they go all-in.
FIXED_SCALE_FACTOR = 0.02  # 2% = $1K / $50K estimated peak
USE_FIXED_SCALE = True  # True = fixed, False = dynamic (old behavior)
FALLBACK_SCALE_RATIO = 0.05  # fallback if dynamic can't estimate

# Slippage guard: skip paper trade if price moved more than this
# from target's entry price
MAX_PRICE_DEVIATION = 0.10  # 10 cents

# Fees
# Polymarket taker fee: up to ~1.56% at 50/50 odds, scales to 0% near extremes.
# Formula: fee_pct = 2 * price * (1 - price) * BASE_FEE_MULTIPLIER
# Only applies to crypto price markets and select sports markets.
# Since the target mostly trades crypto markets, we apply it to all paper trades.
BASE_FEE_MULTIPLIER = 0.03125  # yields 1.5625% max fee at p=0.50
FEES_ENABLED = True

# Spread penalty: simulates paying the ask (taker) instead of the midpoint.
# As a taker we'd pay ~half the bid-ask spread on top of mid.
# Typical Polymarket spreads are 1-4%, so 1% half-spread is conservative.
SPREAD_PENALTY_PCT = 0.01  # 1% added to midpoint to simulate ask-side fill

# Dashboard
DASHBOARD_REFRESH_SECONDS = 10
