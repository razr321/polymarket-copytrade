"""
Background monitor — polls Polymarket for target's positions and feeds the paper trade engine.

Usage:
    python monitor.py              # Run continuously
    python monitor.py --once       # Run once and exit (for testing)
    python monitor.py --reset      # Reset all paper trade data
"""
import sys
import os
import time
import logging
import argparse

# Add parent for imports
sys.path.insert(0, os.path.dirname(__file__))

from api import PolymarketAPI
from engine import PaperTradeEngine
from config import TARGET_ADDRESS, POLL_INTERVAL_SECONDS, OUR_BANKROLL

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("monitor")


def run_once(api: PolymarketAPI, engine: PaperTradeEngine) -> list[dict]:
    """Single poll cycle: fetch positions, detect changes, paper trade."""
    try:
        positions = api.get_positions(TARGET_ADDRESS)
        log.info(f"Fetched {len(positions)} target positions")

        # Fetch target's recent trades for comparison tracking
        target_trades = api.get_trades(TARGET_ADDRESS, limit=200)
        new_trades = engine.ingest_target_trades(target_trades)
        if new_trades > 0:
            log.info(f"Stored {new_trades} new target trades")

        # Get current prices for all tokens
        token_ids = [p.get("asset", p.get("token_id", "")) for p in positions if p.get("asset") or p.get("token_id")]
        prices = api.get_prices_batch(token_ids)
        log.info(f"Fetched prices for {len(prices)}/{len(token_ids)} tokens")

        actions = engine.process_target_positions(positions, prices)

        if actions:
            for a in actions:
                log.info(
                    f"PAPER TRADE: {a['action']} {a['our_size']:.2f} shares of "
                    f"\"{a['market_title'][:60]}\" ({a['outcome']}) @ ${a['our_price']:.3f} "
                    f"= ${abs(a['our_cost']):.2f} | reason={a['reason']}"
                )
        else:
            summary = engine.get_summary()
            log.info(
                f"No changes | Cash: ${summary['cash']:.2f} | "
                f"Positions: {summary['num_positions']} (${summary['positions_value']:.2f}) | "
                f"Total: ${summary['total_value']:.2f} | P&L: ${summary['pnl']:.2f}"
            )

        return actions

    except Exception as e:
        log.error(f"Poll error: {e}", exc_info=True)
        return []


def run_loop(api: PolymarketAPI, engine: PaperTradeEngine):
    """Continuous polling loop."""
    log.info(f"Starting monitor for {TARGET_ADDRESS}")
    log.info(f"Paper bankroll: ${OUR_BANKROLL:.2f}")
    log.info(f"Poll interval: {POLL_INTERVAL_SECONDS}s")
    log.info("Press Ctrl+C to stop\n")

    while True:
        run_once(api, engine)
        time.sleep(POLL_INTERVAL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description="Polymarket copy-trade paper monitor")
    parser.add_argument("--once", action="store_true", help="Run once and exit")
    parser.add_argument("--reset", action="store_true", help="Reset all paper trade data")
    args = parser.parse_args()

    api = PolymarketAPI()
    engine = PaperTradeEngine(bankroll=OUR_BANKROLL)

    if args.reset:
        engine.reset()
        log.info("Paper trade data reset. Starting fresh.")
        return

    if args.once:
        run_once(api, engine)
    else:
        try:
            run_loop(api, engine)
        except KeyboardInterrupt:
            summary = engine.get_summary()
            log.info(f"\nStopped. Final P&L: ${summary['pnl']:.2f} ({summary['pnl_pct']:.1f}%)")


if __name__ == "__main__":
    main()
