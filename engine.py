"""Paper trade engine — detects target position changes and simulates scaled trades."""
import sqlite3
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from config import DB_DIR, DB_PATH, OUR_BANKROLL, FALLBACK_SCALE_RATIO, MAX_PRICE_DEVIATION, BASE_FEE_MULTIPLIER, FEES_ENABLED, SPREAD_PENALTY_PCT, FIXED_SCALE_FACTOR, USE_FIXED_SCALE


def _taker_fee(price: float, size: float) -> float:
    """
    Polymarket taker fee for crypto/sports markets.
    Fee peaks at ~1.56% when price is 0.50, drops to 0% near 0 or 1.
    fee = size * price * 2 * price * (1 - price) * BASE_FEE_MULTIPLIER
    Simplified: fee = notional * 2 * p * (1-p) * multiplier
    """
    if not FEES_ENABLED or price <= 0 or price >= 1:
        return 0.0
    fee_pct = 2 * price * (1 - price) * BASE_FEE_MULTIPLIER
    notional = size * price
    return notional * fee_pct


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PaperTradeEngine:
    """Tracks target positions, detects changes, simulates paper trades."""

    def __init__(self, bankroll: float = OUR_BANKROLL):
        self.bankroll = bankroll
        DB_DIR.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init_db()

    def _init_db(self):
        cur = self.conn.cursor()
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS target_positions (
                token_id TEXT PRIMARY KEY,
                condition_id TEXT,
                market_slug TEXT,
                market_title TEXT,
                outcome TEXT,
                size REAL,
                avg_price REAL,
                current_price REAL,
                initial_value REAL,
                current_value REAL,
                first_seen TEXT,
                last_updated TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS target_trades (
                id TEXT PRIMARY KEY,
                timestamp TEXT,
                timestamp_unix INTEGER,
                side TEXT,
                token_id TEXT,
                condition_id TEXT,
                market_slug TEXT,
                market_title TEXT,
                outcome TEXT,
                size REAL,
                price REAL,
                notional REAL,
                transaction_hash TEXT
            );

            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                action TEXT,
                token_id TEXT,
                condition_id TEXT,
                market_slug TEXT,
                market_title TEXT,
                outcome TEXT,
                target_size REAL,
                target_price REAL,
                our_size REAL,
                our_price REAL,
                our_cost REAL,
                fee REAL DEFAULT 0,
                scale_factor REAL,
                reason TEXT
            );

            CREATE TABLE IF NOT EXISTS paper_positions (
                token_id TEXT PRIMARY KEY,
                condition_id TEXT,
                market_slug TEXT,
                market_title TEXT,
                outcome TEXT,
                size REAL,
                avg_price REAL,
                total_cost REAL,
                opened_at TEXT,
                last_updated TEXT
            );

            CREATE TABLE IF NOT EXISTS closed_positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_id TEXT,
                condition_id TEXT,
                market_slug TEXT,
                market_title TEXT,
                outcome TEXT,
                -- Our paper trade data
                size REAL,
                avg_price REAL,
                total_cost REAL,
                exit_price REAL,
                proceeds REAL,
                pnl REAL,
                pnl_pct REAL,
                fees REAL,
                opened_at TEXT,
                closed_at TEXT,
                -- Target's data for comparison
                target_size REAL,
                target_avg_price REAL,
                target_cost REAL,
                target_exit_price REAL,
                target_pnl REAL,
                target_pnl_pct REAL
            );

            CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                cash REAL,
                positions_value REAL,
                total_value REAL,
                target_deployed REAL,
                num_positions INTEGER,
                scale_factor REAL
            );

            CREATE TABLE IF NOT EXISTS baseline_positions (
                token_id TEXT PRIMARY KEY
            );

            CREATE TABLE IF NOT EXISTS skipped_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                token_id TEXT,
                market_title TEXT,
                outcome TEXT,
                target_size REAL,
                target_price REAL,
                would_cost REAL,
                cash_available REAL,
                reason TEXT
            );

            CREATE TABLE IF NOT EXISTS state (
                key TEXT PRIMARY KEY,
                value TEXT
            );
        """)
        self.conn.commit()

        # Initialize cash if first run
        cash = self._get_state("cash")
        if cash is None:
            self._set_state("cash", str(self.bankroll))

    # ── State helpers ────────────────────────────────────────────

    def _get_state(self, key: str) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def _set_state(self, key: str, value: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
            (key, value),
        )
        self.conn.commit()

    @property
    def cash(self) -> float:
        return float(self._get_state("cash") or self.bankroll)

    @cash.setter
    def cash(self, val: float):
        self._set_state("cash", str(val))

    # ── Sizing ───────────────────────────────────────────────────

    def compute_scale_factor(self, target_positions: list[dict]) -> float:
        """
        Scale factor for sizing our trades relative to target's.
        Fixed mode: uses estimated peak bankroll for consistent sizing.
        Dynamic mode: scales based on current deployed capital (can overshoot).
        """
        if USE_FIXED_SCALE:
            return FIXED_SCALE_FACTOR

        target_deployed = 0.0
        for pos in target_positions:
            size = _safe_float(pos.get("size", 0))
            avg_price = _safe_float(pos.get("avgPrice", 0))
            target_deployed += size * avg_price

        if target_deployed <= 0:
            return FALLBACK_SCALE_RATIO

        scale = self.bankroll / target_deployed
        # Cap scale factor to avoid absurd sizing
        return min(scale, 1.0)

    # ── Position Processing ──────────────────────────────────────

    def process_target_positions(self, positions: list[dict], current_prices: dict[str, float]) -> list[dict]:
        """
        Compare incoming target positions with stored state.
        On first poll, snapshots existing positions as baseline (no paper trades).
        Only paper trades positions that appear AFTER the baseline.
        Returns list of trade actions taken.
        """
        actions = []
        scale_factor = self.compute_scale_factor(positions)
        now = _now()
        baseline_taken = self._get_state("baseline_taken") == "true"

        # Build set of current token IDs
        current_token_ids = set()

        for pos in positions:
            token_id = pos.get("asset", pos.get("token_id", ""))
            if not token_id:
                continue
            current_token_ids.add(token_id)

            size = _safe_float(pos.get("size", 0))
            avg_price = _safe_float(pos.get("avgPrice", 0))
            current_price = current_prices.get(token_id) or _safe_float(pos.get("curPrice", avg_price))
            # Backfill so snapshot gets current prices for all tokens
            if token_id not in current_prices and current_price:
                current_prices[token_id] = current_price
            condition_id = pos.get("conditionId", pos.get("condition_id", ""))
            market_slug = pos.get("slug", pos.get("market", ""))
            market_title = pos.get("title", pos.get("question", market_slug))
            outcome = pos.get("outcome", pos.get("outcomeIndex", ""))
            initial_value = _safe_float(pos.get("initialValue", size * avg_price))
            current_value = _safe_float(pos.get("currentValue", size * current_price))

            # Check if we already track this position
            existing = self.conn.execute(
                "SELECT * FROM target_positions WHERE token_id = ?", (token_id,)
            ).fetchone()

            if existing is None:
                # Store in target_positions either way (for dashboard display)
                self.conn.execute("""
                    INSERT INTO target_positions
                    (token_id, condition_id, market_slug, market_title, outcome,
                     size, avg_price, current_price, initial_value, current_value,
                     first_seen, last_updated, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (token_id, condition_id, market_slug, market_title, outcome,
                      size, avg_price, current_price, initial_value, current_value,
                      now, now, json.dumps(pos)))

                if not baseline_taken:
                    # First poll — mark as baseline, don't paper trade
                    self.conn.execute(
                        "INSERT OR IGNORE INTO baseline_positions (token_id) VALUES (?)",
                        (token_id,),
                    )
                else:
                    # Check if this is a pre-existing position we just hadn't seen yet
                    is_baseline = self.conn.execute(
                        "SELECT 1 FROM baseline_positions WHERE token_id = ?", (token_id,)
                    ).fetchone()
                    if is_baseline:
                        pass  # Pre-existing position, don't trade
                    else:
                        # Genuinely new position after baseline — paper trade it
                        action = self._open_paper_position(
                            token_id, condition_id, market_slug, market_title, outcome,
                            size, avg_price, current_price, scale_factor, "NEW_POSITION"
                        )
                        if action:
                            actions.append(action)

            else:
                old_size = existing["size"]
                size_diff = size - old_size

                # Update target position record
                self.conn.execute("""
                    UPDATE target_positions
                    SET size = ?, avg_price = ?, current_price = ?,
                        initial_value = ?, current_value = ?, last_updated = ?,
                        raw_json = ?
                    WHERE token_id = ?
                """, (size, avg_price, current_price, initial_value, current_value,
                      now, json.dumps(pos), token_id))

                # Detect size increases (added to position)
                if size_diff > old_size * 0.05:  # >5% increase
                    action = self._add_to_paper_position(
                        token_id, condition_id, market_slug, market_title, outcome,
                        size_diff, avg_price, current_price, scale_factor, "SIZE_INCREASE"
                    )
                    if action:
                        actions.append(action)

        # Mark baseline as taken after first poll
        if not baseline_taken:
            # Also add ALL current token_ids to baseline in case some were
            # missed above (e.g., positions without token_id that appeared differently)
            for tid in current_token_ids:
                self.conn.execute(
                    "INSERT OR IGNORE INTO baseline_positions (token_id) VALUES (?)",
                    (tid,),
                )
            self._set_state("baseline_taken", "true")

        # Detect exits — positions that disappeared
        stored_tokens = [r["token_id"] for r in
                         self.conn.execute("SELECT token_id FROM target_positions").fetchall()]

        for token_id in stored_tokens:
            if token_id not in current_token_ids:
                existing = self.conn.execute(
                    "SELECT * FROM target_positions WHERE token_id = ?", (token_id,)
                ).fetchone()
                if existing:
                    current_price = current_prices.get(token_id, existing["current_price"])
                    target_data = {
                        "size": existing["size"],
                        "avg_price": existing["avg_price"],
                        "cost": existing["size"] * existing["avg_price"],
                        "exit_price": current_price,
                    }
                    action = self._close_paper_position(
                        token_id, current_price, scale_factor, "TARGET_EXITED",
                        target_data=target_data,
                    )
                    if action:
                        actions.append(action)
                    self.conn.execute("DELETE FROM target_positions WHERE token_id = ?", (token_id,))

        self.conn.commit()

        # Take portfolio snapshot
        self._take_snapshot(scale_factor, len(current_token_ids), current_prices)

        return actions

    # ── Paper Position Management ────────────────────────────────

    def _open_paper_position(self, token_id, condition_id, market_slug,
                              market_title, outcome, target_size, target_price,
                              current_price, scale_factor, reason) -> Optional[dict]:
        """Open a new paper position."""
        our_size = target_size * scale_factor
        our_price = current_price if current_price else target_price
        our_cost = our_size * our_price
        fee = _taker_fee(our_price, our_size)
        total_outlay = our_cost + fee

        # Check if we have enough cash
        if total_outlay > self.cash:
            # Scale down to fit budget minus fee
            available = self.cash
            our_size = available / (our_price * (1 + 2 * our_price * (1 - our_price) * BASE_FEE_MULTIPLIER)) if our_price > 0 else 0
            our_cost = our_size * our_price
            fee = _taker_fee(our_price, our_size)
            total_outlay = our_cost + fee

        if our_size < 0.01 or our_cost < 0.01:
            # Log skipped trade
            self.conn.execute("""
                INSERT INTO skipped_trades
                (timestamp, token_id, market_title, outcome, target_size,
                 target_price, would_cost, cash_available, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (_now(), token_id, market_title, outcome, target_size,
                  target_price, target_size * scale_factor * (current_price or target_price),
                  self.cash, "INSUFFICIENT_CASH"))
            self.conn.commit()
            return None

        now = _now()

        # Deduct cash (cost + fee)
        self.cash = self.cash - total_outlay

        # Record paper position
        self.conn.execute("""
            INSERT OR REPLACE INTO paper_positions
            (token_id, condition_id, market_slug, market_title, outcome,
             size, avg_price, total_cost, opened_at, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (token_id, condition_id, market_slug, market_title, outcome,
              our_size, our_price, our_cost, now, now))

        # Record trade
        trade = {
            "timestamp": now, "action": "BUY", "token_id": token_id,
            "condition_id": condition_id, "market_slug": market_slug,
            "market_title": market_title, "outcome": outcome,
            "target_size": target_size, "target_price": target_price,
            "our_size": our_size, "our_price": our_price,
            "our_cost": our_cost, "fee": fee, "scale_factor": scale_factor,
            "reason": reason,
        }
        self._record_trade(trade)
        return trade

    def _add_to_paper_position(self, token_id, condition_id, market_slug,
                                market_title, outcome, target_size_diff,
                                target_price, current_price, scale_factor,
                                reason) -> Optional[dict]:
        """Add to an existing paper position."""
        existing = self.conn.execute(
            "SELECT * FROM paper_positions WHERE token_id = ?", (token_id,)
        ).fetchone()

        add_size = target_size_diff * scale_factor
        add_price = current_price if current_price else target_price
        add_cost = add_size * add_price
        fee = _taker_fee(add_price, add_size)
        total_outlay = add_cost + fee

        if total_outlay > self.cash:
            available = self.cash
            add_size = available / (add_price * (1 + 2 * add_price * (1 - add_price) * BASE_FEE_MULTIPLIER)) if add_price > 0 else 0
            add_cost = add_size * add_price
            fee = _taker_fee(add_price, add_size)
            total_outlay = add_cost + fee

        if add_size < 0.01 or add_cost < 0.01:
            return None

        now = _now()
        self.cash = self.cash - total_outlay

        if existing:
            new_size = existing["size"] + add_size
            new_cost = existing["total_cost"] + add_cost
            new_avg = new_cost / new_size if new_size > 0 else 0
            self.conn.execute("""
                UPDATE paper_positions
                SET size = ?, avg_price = ?, total_cost = ?, last_updated = ?
                WHERE token_id = ?
            """, (new_size, new_avg, new_cost, now, token_id))
        else:
            self.conn.execute("""
                INSERT INTO paper_positions
                (token_id, condition_id, market_slug, market_title, outcome,
                 size, avg_price, total_cost, opened_at, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (token_id, condition_id, market_slug, market_title, outcome,
                  add_size, add_price, add_cost, now, now))

        trade = {
            "timestamp": now, "action": "BUY_ADD", "token_id": token_id,
            "condition_id": condition_id, "market_slug": market_slug,
            "market_title": market_title, "outcome": outcome,
            "target_size": target_size_diff, "target_price": target_price,
            "our_size": add_size, "our_price": add_price,
            "our_cost": add_cost, "fee": fee, "scale_factor": scale_factor,
            "reason": reason,
        }
        self._record_trade(trade)
        return trade

    def _close_paper_position(self, token_id, exit_price, scale_factor, reason,
                               target_data: Optional[dict] = None) -> Optional[dict]:
        """Close a paper position (target exited)."""
        existing = self.conn.execute(
            "SELECT * FROM paper_positions WHERE token_id = ?", (token_id,)
        ).fetchone()
        if not existing:
            return None

        now = _now()
        exit_fee = _taker_fee(exit_price, existing["size"])
        gross_proceeds = existing["size"] * exit_price
        proceeds = gross_proceeds - exit_fee
        self.cash = self.cash + proceeds

        # Calculate total fees for this position (entry fees from trade log + exit fee)
        entry_fees = self.conn.execute(
            "SELECT COALESCE(SUM(fee), 0) as f FROM paper_trades WHERE token_id = ? AND action IN ('BUY', 'BUY_ADD')",
            (token_id,)
        ).fetchone()["f"]
        total_fees = entry_fees + exit_fee

        # Record closed position with P&L
        pnl = proceeds - existing["total_cost"]
        pnl_pct = (pnl / existing["total_cost"]) * 100 if existing["total_cost"] > 0 else 0

        # Target's P&L (no fees — they likely use limit orders as maker)
        t = target_data or {}
        target_size = t.get("size", 0)
        target_avg_price = t.get("avg_price", 0)
        target_cost = t.get("cost", 0)
        target_exit_price = t.get("exit_price", exit_price)
        target_proceeds = target_size * target_exit_price
        target_pnl = target_proceeds - target_cost if target_cost > 0 else 0
        target_pnl_pct = (target_pnl / target_cost) * 100 if target_cost > 0 else 0

        self.conn.execute("""
            INSERT INTO closed_positions
            (token_id, condition_id, market_slug, market_title, outcome,
             size, avg_price, total_cost, exit_price, proceeds, pnl, pnl_pct,
             fees, opened_at, closed_at,
             target_size, target_avg_price, target_cost, target_exit_price,
             target_pnl, target_pnl_pct)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (token_id, existing["condition_id"], existing["market_slug"],
              existing["market_title"], existing["outcome"],
              existing["size"], existing["avg_price"], existing["total_cost"],
              exit_price, proceeds, pnl, pnl_pct, total_fees,
              existing["opened_at"], now,
              target_size, target_avg_price, target_cost, target_exit_price,
              target_pnl, target_pnl_pct))

        trade = {
            "timestamp": now, "action": "SELL", "token_id": token_id,
            "condition_id": existing["condition_id"],
            "market_slug": existing["market_slug"],
            "market_title": existing["market_title"],
            "outcome": existing["outcome"],
            "target_size": 0, "target_price": exit_price,
            "our_size": existing["size"], "our_price": exit_price,
            "our_cost": -proceeds, "fee": exit_fee, "scale_factor": scale_factor,
            "reason": reason,
        }
        self._record_trade(trade)

        self.conn.execute("DELETE FROM paper_positions WHERE token_id = ?", (token_id,))
        self.conn.commit()
        return trade

    def _record_trade(self, trade: dict):
        self.conn.execute("""
            INSERT INTO paper_trades
            (timestamp, action, token_id, condition_id, market_slug,
             market_title, outcome, target_size, target_price,
             our_size, our_price, our_cost, fee, scale_factor, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade["timestamp"], trade["action"], trade["token_id"],
            trade["condition_id"], trade["market_slug"], trade["market_title"],
            trade["outcome"], trade["target_size"], trade["target_price"],
            trade["our_size"], trade["our_price"], trade["our_cost"],
            trade.get("fee", 0), trade["scale_factor"], trade["reason"],
        ))
        self.conn.commit()

    def _take_snapshot(self, scale_factor: float, num_positions: int,
                       current_prices: dict[str, float] = None):
        """Record portfolio snapshot for P&L tracking using mark-to-market prices.
        Uses the same price source as get_summary() for consistency."""
        paper_positions = self.conn.execute("SELECT * FROM paper_positions").fetchall()

        # Build price map from target_positions.current_price (updated each cycle)
        # This matches get_summary() logic exactly
        target_prices = {
            r["token_id"]: r["current_price"]
            for r in self.conn.execute("SELECT token_id, current_price FROM target_positions").fetchall()
            if r["current_price"]
        }
        # Overlay any CLOB midpoint prices passed in (freshest)
        if current_prices:
            target_prices.update({k: v for k, v in current_prices.items() if v})

        positions_value = sum(
            r["size"] * target_prices.get(r["token_id"], r["avg_price"])
            for r in paper_positions
        )
        cash = self.cash
        total = cash + positions_value
        target_deployed = sum(
            r["size"] * r["avg_price"]
            for r in self.conn.execute("SELECT * FROM target_positions").fetchall()
        )

        self.conn.execute("""
            INSERT INTO portfolio_snapshots
            (timestamp, cash, positions_value, total_value,
             target_deployed, num_positions, scale_factor)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (_now(), cash, positions_value, total, target_deployed,
              num_positions, scale_factor))
        self.conn.commit()

    # ── Query Methods (for dashboard) ────────────────────────────

    def get_paper_positions(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM paper_positions ORDER BY opened_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_target_positions(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM target_positions ORDER BY current_value DESC").fetchall()
        return [dict(r) for r in rows]

    def get_closed_positions(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM closed_positions ORDER BY closed_at DESC").fetchall()
        return [dict(r) for r in rows]

    def ingest_target_trades(self, trades: list[dict]) -> int:
        """Store target's individual trades. Returns count of new trades inserted."""
        new_count = 0
        for t in trades:
            tx_hash = t.get("transactionHash", "")
            trade_id = f"{t.get('timestamp', '')}_{t.get('asset', '')}_{tx_hash}"

            if self.conn.execute("SELECT id FROM target_trades WHERE id = ?", (trade_id,)).fetchone():
                continue

            ts_unix = int(t.get("timestamp", 0))
            ts_iso = datetime.fromtimestamp(ts_unix, tz=timezone.utc).isoformat() if ts_unix else _now()
            size = _safe_float(t.get("size", 0))
            price = _safe_float(t.get("price", 0))
            outcome = t.get("outcome", "")
            if not outcome:
                idx = t.get("outcomeIndex")
                outcome = "Yes" if idx == 0 else "No" if idx == 1 else str(idx)

            self.conn.execute("""
                INSERT OR IGNORE INTO target_trades
                (id, timestamp, timestamp_unix, side, token_id, condition_id,
                 market_slug, market_title, outcome, size, price, notional,
                 transaction_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                trade_id, ts_iso, ts_unix,
                t.get("side", ""), t.get("asset", ""),
                t.get("conditionId", ""),
                t.get("slug", t.get("marketSlug", "")),
                t.get("title", ""), outcome,
                size, price, size * price, tx_hash,
            ))
            new_count += 1

        if new_count > 0:
            self.conn.commit()
        return new_count

    def process_trades_fast(self, trades: list[dict], get_price_fn=None) -> list[dict]:
        """
        Trade-driven detection: immediately paper trade new BUY trades
        from the target's trade feed. Fetches current midpoint for each
        new token to get realistic fill price (captures slippage honestly).

        get_price_fn: callable(token_id) -> float or None (e.g., api.get_price)
        """
        actions = []
        baseline_taken = self._get_state("baseline_taken") == "true"
        if not baseline_taken:
            return actions  # Wait for position-based baseline first

        for t in trades:
            tx_hash = t.get("transactionHash", "")
            trade_id = f"{t.get('timestamp', '')}_{t.get('asset', '')}_{tx_hash}"

            # Skip if already processed
            processed_key = f"processed_trade_{trade_id}"
            if self._get_state(processed_key):
                continue

            side = t.get("side", "")
            if side != "BUY":
                continue  # Only copy buys; exits handled by position diff

            token_id = t.get("asset", "")
            if not token_id:
                continue

            # Skip baseline positions
            is_baseline = self.conn.execute(
                "SELECT 1 FROM baseline_positions WHERE token_id = ?", (token_id,)
            ).fetchone()
            if is_baseline:
                continue

            # Check if we already have a paper position (avoid duplicate opens)
            existing_paper = self.conn.execute(
                "SELECT * FROM paper_positions WHERE token_id = ?", (token_id,)
            ).fetchone()

            size = _safe_float(t.get("size", 0))
            target_price = _safe_float(t.get("price", 0))
            if size <= 0 or target_price <= 0:
                continue

            # Get OUR realistic fill price: current midpoint + spread penalty
            # Midpoint is between bid/ask; as taker we'd pay the ask (~mid + half-spread)
            our_price = None
            if get_price_fn:
                try:
                    our_price = get_price_fn(token_id)
                except Exception:
                    pass
            if our_price is None:
                our_price = target_price  # fallback
            # Apply spread penalty to simulate taker fill at ask side
            our_price = our_price * (1 + SPREAD_PENALTY_PCT)

            # Scale factor: fixed or dynamic
            if USE_FIXED_SCALE:
                scale_factor = FIXED_SCALE_FACTOR
            else:
                target_deployed = sum(
                    r["size"] * r["avg_price"]
                    for r in self.conn.execute("SELECT size, avg_price FROM target_positions").fetchall()
                )
                scale_factor = (self.bankroll / target_deployed) if target_deployed > 0 else FALLBACK_SCALE_RATIO
                scale_factor = min(scale_factor, 1.0)

            condition_id = t.get("conditionId", "")
            market_slug = t.get("slug", t.get("marketSlug", ""))
            market_title = t.get("title", "")
            outcome = t.get("outcome", "")
            if not outcome:
                idx = t.get("outcomeIndex")
                outcome = "Yes" if idx == 0 else "No" if idx == 1 else str(idx)

            if existing_paper:
                action = self._add_to_paper_position(
                    token_id, condition_id, market_slug, market_title, outcome,
                    size, target_price, our_price, scale_factor, "TRADE_DETECTED"
                )
            else:
                action = self._open_paper_position(
                    token_id, condition_id, market_slug, market_title, outcome,
                    size, target_price, our_price, scale_factor, "TRADE_DETECTED"
                )

            if action:
                actions.append(action)

            # Mark as processed
            self._set_state(processed_key, "1")

        return actions

    def get_target_trades(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM target_trades ORDER BY timestamp_unix DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_skipped_trades(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM skipped_trades ORDER BY timestamp DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_skipped_stats(self) -> dict:
        """Stats on skipped trades for bankroll management insights."""
        total = self.conn.execute("SELECT COUNT(*) as c FROM skipped_trades").fetchone()["c"]
        total_would_cost = self.conn.execute(
            "SELECT COALESCE(SUM(would_cost), 0) as s FROM skipped_trades"
        ).fetchone()["s"]
        return {"skipped_count": total, "skipped_would_cost": total_would_cost}

    def get_trade_comparison(self, limit: int = 100) -> list[dict]:
        """
        Build a side-by-side comparison of target trades vs our paper trades.

        Many-to-one matching: our polling often splits a single target trade
        into multiple SIZE_INCREASE detections. Each of our trades matches to
        the closest target trade by time (same token + side). Multiple of our
        trades CAN match the same target trade — this is expected since our
        3s polling fragments their trades.

        Falls back to position avgPrice if no target trade exists for that token.
        """
        our_trades = self.get_trade_log(limit=limit)
        # Fetch all target trades (no limit) for best matching coverage
        target_trades = self.get_target_trades(limit=100000)

        # Index target trades by (token_id, side) for lookup
        target_by_key: dict[tuple[str, str], list[dict]] = {}
        for tt in target_trades:
            key = (tt["token_id"], tt["side"])
            if key not in target_by_key:
                target_by_key[key] = []
            target_by_key[key].append(tt)

        comparison = []
        for ours in our_trades:
            tid = ours["token_id"]
            our_side = "BUY" if ours["action"] in ("BUY", "BUY_ADD") else "SELL"
            our_ts = ours["timestamp"]

            # Parse our timestamp to unix for comparison
            try:
                our_unix = datetime.fromisoformat(our_ts).timestamp()
            except (ValueError, TypeError):
                our_unix = 0

            # Find closest target trade by time (same token + side)
            # Allow many-to-one: don't track used IDs
            candidates = target_by_key.get((tid, our_side), [])
            best_match = None
            best_time_diff = float("inf")

            for c in candidates:
                time_diff = abs(c["timestamp_unix"] - our_unix)
                if time_diff < best_time_diff:
                    best_time_diff = time_diff
                    best_match = c

            if best_match:
                target_price = best_match["price"]
                target_size = best_match["size"]
                price_source = "trade"
                match_delay = best_time_diff
            else:
                # Fallback: use position avgPrice (blended average, not individual trade)
                target_price = ours["target_price"]
                target_size = ours["target_size"]
                price_source = "pos_avg"
                match_delay = None

            # Delta: positive = we paid more (worse for buys)
            price_delta = ours["our_price"] - target_price if target_price else 0
            fee = ours.get("fee", 0) or 0
            fee_per_share = fee / ours["our_size"] if ours["our_size"] > 0 else 0
            delta_incl_fees = price_delta + fee_per_share

            comparison.append({
                "timestamp": ours["timestamp"],
                "action": ours["action"],
                "market_title": ours["market_title"],
                "outcome": ours["outcome"],
                "target_price": target_price,
                "target_size": target_size,
                "our_price": ours["our_price"],
                "our_size": ours["our_size"],
                "price_delta": price_delta,
                "fee_per_share": fee_per_share,
                "delta_incl_fees": delta_incl_fees,
                "fee": fee,
                "our_cost": ours["our_cost"],
                "price_source": price_source,
                "match_delay_s": match_delay,
            })

        return comparison

    def get_trade_log(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM paper_trades ORDER BY timestamp DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_snapshots(self, limit: int = 100000, since: str = None) -> list[dict]:
        if since:
            rows = self.conn.execute(
                "SELECT * FROM portfolio_snapshots WHERE timestamp >= ? ORDER BY timestamp ASC LIMIT ?",
                (since, limit)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM portfolio_snapshots ORDER BY timestamp ASC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def get_summary(self) -> dict:
        cash = self.cash
        positions = self.get_paper_positions()
        # Mark-to-market: use current price from target_positions, fall back to avg_price
        target_prices = {
            r["token_id"]: r["current_price"]
            for r in self.conn.execute("SELECT token_id, current_price FROM target_positions").fetchall()
            if r["current_price"]
        }
        positions_value = sum(
            p["size"] * target_prices.get(p["token_id"], p["avg_price"])
            for p in positions
        )
        total = cash + positions_value
        pnl = total - self.bankroll
        pnl_pct = (pnl / self.bankroll) * 100 if self.bankroll > 0 else 0

        trade_count = self.conn.execute("SELECT COUNT(*) as c FROM paper_trades").fetchone()["c"]
        total_fees_row = self.conn.execute("SELECT COALESCE(SUM(fee), 0) as f FROM paper_trades").fetchone()
        total_fees = total_fees_row["f"]

        return {
            "bankroll": self.bankroll,
            "cash": cash,
            "positions_value": positions_value,
            "total_value": total,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "num_positions": len(positions),
            "total_trades": trade_count,
            "total_fees": total_fees,
            **self.get_skipped_stats(),
        }

    def get_performance_stats(self) -> dict:
        """Comprehensive performance statistics."""
        closed = self.get_closed_positions()
        snapshots = self.get_snapshots(limit=100000)
        summary = self.get_summary()

        stats = {}

        # ── Trade-level stats ──
        if closed:
            pnls_pct = [c["pnl_pct"] for c in closed if c["pnl_pct"] is not None]
            pnls_abs = [c["pnl"] for c in closed if c["pnl"] is not None]
            costs = [c["total_cost"] for c in closed if c["total_cost"]]

            winners = [p for p in pnls_pct if p > 0]
            losers = [p for p in pnls_pct if p < 0]
            gross_profit = sum(p for p in pnls_abs if p > 0)
            gross_loss = abs(sum(p for p in pnls_abs if p < 0))

            stats["total_closed"] = len(closed)
            stats["winners"] = len(winners)
            stats["losers"] = len(losers)
            stats["win_rate"] = (len(winners) / len(closed)) * 100 if closed else 0

            # Dollar-weighted EV: total closed P&L / total capital deployed
            total_closed_pnl = sum(pnls_abs)
            total_deployed = sum(costs) if costs else 1
            stats["ev_per_trade_pct"] = (total_closed_pnl / total_deployed) * 100 if total_deployed > 0 else 0
            stats["ev_per_trade_dollar"] = total_closed_pnl / len(closed) if closed else 0
            stats["avg_win_pct"] = sum(winners) / len(winners) if winners else 0
            stats["avg_loss_pct"] = sum(losers) / len(losers) if losers else 0

            stats["max_win_pct"] = max(pnls_pct) if pnls_pct else 0
            stats["max_loss_pct"] = min(pnls_pct) if pnls_pct else 0
            stats["max_win_abs"] = max(pnls_abs) if pnls_abs else 0
            stats["max_loss_abs"] = min(pnls_abs) if pnls_abs else 0

            stats["profit_factor"] = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")

            # Payoff ratio (avg win / avg loss magnitude)
            stats["payoff_ratio"] = (
                (stats["avg_win_pct"] / abs(stats["avg_loss_pct"]))
                if stats["avg_loss_pct"] != 0 else float("inf")
            )
        else:
            stats["total_closed"] = 0
            stats["winners"] = 0
            stats["losers"] = 0
            stats["win_rate"] = 0
            stats["ev_per_trade_pct"] = 0
            stats["avg_win_pct"] = 0
            stats["avg_loss_pct"] = 0
            stats["max_win_pct"] = 0
            stats["max_loss_pct"] = 0
            stats["max_win_abs"] = 0
            stats["max_loss_abs"] = 0
            stats["profit_factor"] = 0
            stats["payoff_ratio"] = 0

        # ── Portfolio-level stats from snapshots ──
        if len(snapshots) >= 2:
            values = [s["total_value"] for s in snapshots]
            timestamps = [s["timestamp"] for s in snapshots]
            bankroll = self.bankroll
            current_value = summary["total_value"]

            # Parse first and last timestamp for duration
            t_first = datetime.fromisoformat(timestamps[0])
            t_last = datetime.fromisoformat(timestamps[-1])
            duration_days = max((t_last - t_first).total_seconds() / 86400, 1 / 1440)  # min 1 minute

            # Total return — always vs bankroll (consistent with top metrics)
            total_return = (current_value / bankroll) - 1 if bankroll > 0 else 0
            stats["total_return_pct"] = total_return * 100

            # CAGR removed — not meaningful for short durations

            # Snapshot-to-snapshot returns for Sharpe/Sortino
            returns = []
            for i in range(1, len(values)):
                if values[i - 1] > 0:
                    returns.append((values[i] / values[i - 1]) - 1)

            if len(returns) >= 2:
                # Estimate periods per day from snapshot frequency
                avg_interval_s = (t_last - t_first).total_seconds() / (len(snapshots) - 1)
                periods_per_day = 86400 / max(avg_interval_s, 1)
                periods_per_year = periods_per_day * 365

                mean_ret = sum(returns) / len(returns)
                variance = sum((r - mean_ret) ** 2 for r in returns) / (len(returns) - 1)
                std_ret = math.sqrt(variance) if variance > 0 else 0

                # Sharpe (annualized, assuming 0 risk-free rate)
                stats["sharpe"] = (
                    (mean_ret / std_ret) * math.sqrt(periods_per_year)
                    if std_ret > 0 else 0
                )

                # Sortino (only downside deviation)
                downside = [r for r in returns if r < 0]
                if len(downside) >= 2:
                    down_var = sum(r ** 2 for r in downside) / len(downside)
                    down_std = math.sqrt(down_var)
                    stats["sortino"] = (
                        (mean_ret / down_std) * math.sqrt(periods_per_year)
                        if down_std > 0 else 0
                    )
                else:
                    stats["sortino"] = float("inf") if mean_ret > 0 else 0

                # Calmar = CAGR / max drawdown
                # (computed below)
            else:
                stats["sharpe"] = 0
                stats["sortino"] = 0

            # Max drawdown — start from bankroll as initial peak
            peak = bankroll
            max_dd = 0
            for v in values:
                if v > peak:
                    peak = v
                dd = (peak - v) / peak if peak > 0 else 0
                if dd > max_dd:
                    max_dd = dd
            stats["max_drawdown_pct"] = max_dd * 100

            stats["duration_hours"] = duration_days * 24
            stats["num_snapshots"] = len(snapshots)
        else:
            stats["total_return_pct"] = 0
            stats["sharpe"] = 0
            stats["sortino"] = 0
            stats["max_drawdown_pct"] = 0
            stats["duration_hours"] = 0
            stats["num_snapshots"] = len(snapshots)

        # Fees as % of capital deployed
        total_cost_deployed = sum(
            c["total_cost"] for c in closed if c["total_cost"]
        ) if closed else 0
        total_fees = summary["total_fees"]
        stats["fees_pct_of_deployed"] = (
            (total_fees / total_cost_deployed) * 100 if total_cost_deployed > 0 else 0
        )
        stats["total_fees"] = total_fees

        return stats

    def get_analytics(self) -> dict:
        """Breakdown of P&L by asset, direction, timeframe, hour-of-day."""
        import re
        closed = self.get_closed_positions()
        if not closed:
            return {}

        def _parse_title(title):
            """Extract asset, direction, and timeframe from market title."""
            title = title or ""
            # Asset
            asset = "Other"
            for a in ["Bitcoin", "Ethereum", "XRP", "Solana", "Dogecoin", "Cardano"]:
                if a.lower() in title.lower():
                    asset = {"Bitcoin": "BTC", "Ethereum": "ETH", "Solana": "SOL",
                             "Dogecoin": "DOGE", "Cardano": "ADA"}.get(a, a.upper())
                    break

            # Timeframe from time window (e.g., "7:30PM-7:35PM" = 5min)
            timeframe = "Unknown"
            time_match = re.search(r'(\d{1,2}):?(\d{2})?(AM|PM)-(\d{1,2}):?(\d{2})?(AM|PM)', title)
            if time_match:
                h1 = int(time_match.group(1))
                m1 = int(time_match.group(2) or 0)
                ap1 = time_match.group(3)
                h2 = int(time_match.group(4))
                m2 = int(time_match.group(5) or 0)
                # Convert to 24h for diff
                if ap1 == "PM" and h1 != 12: h1 += 12
                if ap1 == "AM" and h1 == 12: h1 = 0
                if ap2 := time_match.group(6):
                    if ap2 == "PM" and h2 != 12: h2 += 12
                    if ap2 == "AM" and h2 == 12: h2 = 0
                mins = (h2 * 60 + m2) - (h1 * 60 + m1)
                if mins < 0: mins += 24 * 60  # crosses midnight
                if mins <= 5: timeframe = "5min"
                elif mins <= 15: timeframe = "15min"
                elif mins <= 60: timeframe = "1hr"
                elif mins <= 1440: timeframe = "1day"
                else: timeframe = f"{mins}min"
            elif re.search(r'\d{1,2}(AM|PM)\s+ET', title):
                # Single time = day-level resolution (e.g., "March 15, 5PM ET")
                timeframe = "1hr+"
            return asset, timeframe

        def _parse_hour(ts):
            """Extract hour of day (UTC) from ISO timestamp."""
            try:
                dt = datetime.fromisoformat(ts)
                return dt.hour
            except:
                return None

        def _aggregate(rows, key_fn, label):
            """Group closed positions by key_fn, compute stats for us and target."""
            groups = {}
            for c in rows:
                key = key_fn(c)
                if key is None:
                    continue
                if key not in groups:
                    groups[key] = {"trades": 0, "our_pnl": 0, "our_cost": 0,
                                   "target_pnl": 0, "target_cost": 0,
                                   "our_wins": 0, "target_wins": 0}
                g = groups[key]
                g["trades"] += 1
                g["our_pnl"] += c.get("pnl") or 0
                g["our_cost"] += c.get("total_cost") or 0
                g["target_pnl"] += c.get("target_pnl") or 0
                g["target_cost"] += c.get("target_cost") or 0
                if (c.get("pnl") or 0) > 0: g["our_wins"] += 1
                if (c.get("target_pnl") or 0) > 0: g["target_wins"] += 1

            result = []
            for key, g in sorted(groups.items(), key=lambda x: x[1]["our_pnl"], reverse=True):
                our_roi = (g["our_pnl"] / g["our_cost"] * 100) if g["our_cost"] > 0 else 0
                tgt_roi = (g["target_pnl"] / g["target_cost"] * 100) if g["target_cost"] > 0 else 0
                our_wr = (g["our_wins"] / g["trades"] * 100) if g["trades"] > 0 else 0
                tgt_wr = (g["target_wins"] / g["trades"] * 100) if g["trades"] > 0 else 0
                result.append({
                    label: key,
                    "Trades": g["trades"],
                    "Our P&L": g["our_pnl"],
                    "Our ROI%": our_roi,
                    "Our WR%": our_wr,
                    "Target P&L": g["target_pnl"],
                    "Target ROI%": tgt_roi,
                    "Target WR%": tgt_wr,
                })
            return result

        # Pre-parse titles
        for c in closed:
            c["_asset"], c["_timeframe"] = _parse_title(c.get("market_title"))
            c["_hour"] = _parse_hour(c.get("opened_at"))
            c["_direction"] = c.get("outcome", "Unknown")

        analytics = {
            "by_asset": _aggregate(closed, lambda c: c["_asset"], "Asset"),
            "by_direction": _aggregate(closed, lambda c: c["_direction"], "Direction"),
            "by_timeframe": _aggregate(closed, lambda c: c["_timeframe"], "Timeframe"),
            "by_hour": _aggregate(closed, lambda c: c["_hour"], "Hour (UTC)"),
        }
        return analytics

    def get_daily_returns(self) -> list[dict]:
        """Rolling daily returns: realized, unrealized, and total P&L per day."""
        # Get daily portfolio values from snapshots (first & last per day)
        snapshots = self.conn.execute("""
            SELECT DATE(timestamp) as day,
                   MIN(timestamp) as first_ts, MAX(timestamp) as last_ts
            FROM portfolio_snapshots
            GROUP BY DATE(timestamp)
            ORDER BY day
        """).fetchall()
        if not snapshots:
            return []

        # Get portfolio value at specific timestamps
        def _value_at(ts):
            row = self.conn.execute(
                "SELECT cash + positions_value as v FROM portfolio_snapshots WHERE timestamp = ?",
                (ts,)
            ).fetchone()
            return row["v"] if row else 0

        # Get daily realized P&L from closed positions
        daily_realized = {}
        for row in self.conn.execute("""
            SELECT DATE(closed_at) as day, SUM(pnl) as realized
            FROM closed_positions
            GROUP BY DATE(closed_at)
        """).fetchall():
            daily_realized[row["day"]] = row["realized"] or 0

        bankroll = self.bankroll
        results = []
        cumulative = 0
        prev_end_value = bankroll

        for snap in snapshots:
            day = snap["day"]
            start_value = prev_end_value
            end_value = _value_at(snap["last_ts"])

            realized = daily_realized.get(day, 0)
            total = end_value - start_value
            unrealized = total - realized

            cumulative += total
            results.append({
                "date": day,
                "realized": round(realized, 2),
                "unrealized": round(unrealized, 2),
                "total": round(total, 2),
                "cumulative": round(cumulative, 2),
                "portfolio_value": round(end_value, 2),
            })
            prev_end_value = end_value

        return results

    def reset(self):
        """Reset all paper trading data."""
        self.conn.executescript("""
            DELETE FROM target_positions;
            DELETE FROM target_trades;
            DELETE FROM paper_trades;
            DELETE FROM paper_positions;
            DELETE FROM closed_positions;
            DELETE FROM skipped_trades;
            DELETE FROM portfolio_snapshots;
            DELETE FROM baseline_positions;
            DELETE FROM state;
        """)
        self._set_state("cash", str(self.bankroll))
        self.conn.commit()


def _safe_float(val, default=0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default
