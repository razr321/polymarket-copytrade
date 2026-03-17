"""Polymarket API client for monitoring positions and market data."""
import time
import requests
from typing import Optional
from config import DATA_API, GAMMA_API, CLOB_API


class PolymarketAPI:
    """Lightweight client for Polymarket public APIs."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "polymarket-copytrade-paper/1.0",
        })
        self._market_cache: dict = {}
        self._cache_ttl = 300  # 5 min cache for market info

    # ── Position & Trade Monitoring ──────────────────────────────

    def get_positions(self, address: str, limit: int = 100) -> list[dict]:
        """Get current open positions for a wallet address."""
        positions = []
        offset = 0
        while True:
            resp = self.session.get(
                f"{DATA_API}/positions",
                params={"user": address, "limit": limit, "offset": offset, "sizeThreshold": 0.1},
                timeout=15,
            )
            resp.raise_for_status()
            batch = resp.json()
            if not batch:
                break
            positions.extend(batch)
            if len(batch) < limit:
                break
            offset += limit
        return positions

    def get_trades(self, address: str, limit: int = 50, before: Optional[str] = None) -> list[dict]:
        """Get recent trades for a wallet address."""
        params = {"user": address, "limit": limit}
        if before:
            params["before"] = before
        resp = self.session.get(f"{DATA_API}/trades", params=params, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def get_activity(self, address: str, limit: int = 50, offset: int = 0) -> list[dict]:
        """Get activity feed for a wallet address."""
        resp = self.session.get(
            f"{DATA_API}/activity",
            params={"user": address, "limit": limit, "offset": offset},
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()

    # ── Market Data ──────────────────────────────────────────────

    def get_market(self, condition_id: str) -> dict:
        """Get market info by condition ID (cached)."""
        now = time.time()
        cached = self._market_cache.get(condition_id)
        if cached and (now - cached["_fetched_at"]) < self._cache_ttl:
            return cached

        resp = self.session.get(
            f"{GAMMA_API}/markets",
            params={"condition_id": condition_id},
            timeout=15,
        )
        resp.raise_for_status()
        markets = resp.json()
        if markets:
            market = markets[0] if isinstance(markets, list) else markets
            market["_fetched_at"] = now
            self._market_cache[condition_id] = market
            return market
        return {}

    def get_market_by_slug(self, slug: str) -> dict:
        """Get market info by slug."""
        resp = self.session.get(
            f"{GAMMA_API}/markets",
            params={"slug": slug},
            timeout=15,
        )
        resp.raise_for_status()
        markets = resp.json()
        if markets:
            return markets[0] if isinstance(markets, list) else markets
        return {}

    def get_price(self, token_id: str) -> Optional[float]:
        """Get current mid price for a token."""
        try:
            resp = self.session.get(
                f"{CLOB_API}/midpoint",
                params={"token_id": token_id},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            mid = data.get("mid")
            if mid is not None:
                return float(mid)
        except Exception:
            pass
        return None

    def get_prices_batch(self, token_ids: list[str]) -> dict[str, float]:
        """Get current prices for multiple tokens (concurrent)."""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        prices = {}
        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = {executor.submit(self.get_price, tid): tid for tid in token_ids}
            for future in as_completed(futures):
                tid = futures[future]
                try:
                    p = future.result()
                    if p is not None:
                        prices[tid] = p
                except Exception:
                    pass
        return prices
