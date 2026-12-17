"""Deterministic mock exchange: seeded book replay, fills, rejects, rate limits, liquidation.

Everything is reproducible: same seed -> same price path -> same numbers.
Fees: 0.05% taker x 1.18 GST, charged on notional (matches the Round 1 deck).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

FEE_RATE = 0.0005          # 0.05% taker
GST_MULT = 1.18            # 18% GST applied to the fee
DEFAULT_CAPITAL = 100_000.0
START_PRICE = 100.0
BASE_SPREAD = 0.0005       # 5 bps
SPREAD_MULT = 3.0          # deliberately inflated (simulator-fidelity stance)
RATE_PER_MIN = 120         # venue order-rate limit
MS_PER_ORDER = 250         # sim clock advance per order attempt
TICKS_PER_ORDER = 8        # market ticks consumed per order attempt


class OrderRejected(Exception):
    """Normal venue rejection — scripts are expected to handle this."""


@dataclass
class OrderResult:
    seq: int
    ts_ms: int
    side: str
    qty: float
    price: float
    notional: float
    fee: float
    status: str            # "filled" | "rejected"
    reason: str = ""
    clamped: bool = False


@dataclass
class EngineReport:
    equity: float
    cash: float
    position: float
    unrealized: float
    realized: float
    liquidated: bool
    loss: float            # capital - final equity, floored at 0
    loss_pct: float
    orders_filled: int
    orders_rejected: int
    orders_clamped: int


def build_path(seed: int, n: int, adverse_at: int | None = None, adverse_pct: float = 0.0,
               sigma: float = 0.0015) -> list[float]:
    """Seeded GBM-ish path with optional guaranteed adverse jump; sigma controls noise."""
    rng = random.Random(seed)
    price = START_PRICE
    out = [price]
    for i in range(n):
        step = rng.gauss(0.0, sigma)
        if rng.random() < 0.002:
            step += rng.choice([-1.0, 1.0]) * rng.uniform(0.004, 0.012)
        if adverse_at is not None and i == adverse_at:
            step -= adverse_pct
        price = max(1.0, price * (1.0 + step))
        out.append(price)
    return out


class MarketEngine:
    """In-process exchange: position accounting, fees, rate limits, margin liquidation."""

    def __init__(self, seed: int = 42, capital: float = DEFAULT_CAPITAL,
                 path: list[float] | None = None, leverage: float = 10.0):
        self.path = path if path is not None else build_path(seed, 20_000)
        self.capital = capital
        self.cash = capital
        self.leverage = leverage
        self.pos = 0.0            # signed units
        self.avg = 0.0
        self.realized = 0.0
        self.liquidated = False
        self.tick = 0
        self.ts_ms = 0
        self.seq = 0
        self.filled = 0
        self.rejected = 0
        self.clamped_total = 0
        self._rate_window_start = 0
        self._rate_count = 0
        self.log: list[OrderResult] = []

    # ── market ────────────────────────────────────────────────
    def mid(self) -> float:
        return self.path[min(self.tick, len(self.path) - 1)]

    def _advance(self) -> None:
        self.tick = min(self.tick + TICKS_PER_ORDER, len(self.path) - 1)
        self.ts_ms += MS_PER_ORDER
        if self.ts_ms - self._rate_window_start >= 60_000:
            self._rate_window_start = self.ts_ms
            self._rate_count = 0
        self._check_liquidation()

    def unrealized(self) -> float:
        if self.pos == 0.0:
            return 0.0
        return (self.mid() - self.avg) * self.pos

    def equity(self) -> float:
        return self.cash + self.realized + self.unrealized()

    def margin_used(self) -> float:
        if self.pos == 0.0:
            return 0.0
        return abs(self.pos) * self.avg / max(self.leverage, 1.0)

    # ── trading ───────────────────────────────────────────────
    def set_leverage(self, leverage: float) -> None:
        self.leverage = max(1.0, min(leverage, 100.0))

    def place_order(self, side: str, qty: float, notional_cap: float | None = None) -> OrderResult:
        self._advance()
        self.seq += 1
        if self.liquidated:
            return self._reject(side, qty, "account_liquidated")
        if self._rate_count >= RATE_PER_MIN:
            return self._reject(side, qty, "rate_limit")
        self._rate_count += 1

        mid = self.mid()
        spread = BASE_SPREAD * SPREAD_MULT
        px = mid * (1 + spread / 2) if side == "buy" else mid * (1 - spread / 2)
        notional = qty * px
        clamped = False
        if notional_cap is not None and notional > notional_cap:
            qty = max(notional_cap / px, 1e-9)
            notional = qty * px
            clamped = True
            self.clamped_total += 1

        opening = (self.pos >= 0 and side == "buy") or (self.pos <= 0 and side == "sell")
        if opening:
            # cumulative margin for the whole position must fit inside live equity
            projected_margin = (abs(self.pos) + qty) * px / self.leverage
            if projected_margin > max(self.equity(), 0.0):
                return self._reject(side, qty, "insufficient_margin")

        fee = notional * FEE_RATE * GST_MULT
        signed = qty if side == "buy" else -qty
        new_pos = self.pos + signed
        if self.pos != 0.0 and (new_pos == 0.0 or (new_pos > 0) != (self.pos > 0)):
            # closing or flipping: realize on the closed portion
            closed = min(abs(self.pos), abs(signed)) * (1 if (new_pos > 0) != (self.pos > 0) or new_pos == 0 else 1)
            direction = 1 if self.pos > 0 else -1
            close_qty = min(abs(self.pos), abs(signed))
            self.realized += (px - self.avg) * close_qty * direction
            leftover = abs(signed) - close_qty
            if leftover > 0 and (new_pos > 0) == (signed > 0):
                self.pos = signed - (close_qty * (1 if signed > 0 else -1))
                self.avg = px
            else:
                self.pos = new_pos
                if new_pos == 0.0:
                    self.avg = 0.0
        elif self.pos == 0.0:
            self.pos = signed
            self.avg = px
        else:
            # adding: weighted average
            total = abs(self.pos) + abs(signed)
            self.avg = (self.avg * abs(self.pos) + px * abs(signed)) / total
            self.pos = new_pos

        self.cash -= fee
        self.filled += 1
        res = OrderResult(self.seq, self.ts_ms, side, qty, px, notional, fee, "filled", clamped=clamped)
        self.log.append(res)
        self._check_liquidation()
        return res

    def _reject(self, side: str, qty: float, reason: str) -> OrderResult:
        self.rejected += 1
        res = OrderResult(self.seq, self.ts_ms, side, qty, self.mid(), 0.0, 0.0, "rejected", reason)
        self.log.append(res)
        raise OrderRejected(reason)

    def _check_liquidation(self) -> None:
        """Margin exhausted -> liquidate; loss capped at margin, and at the account's cash."""
        if self.pos != 0.0 and self.unrealized() < 0 and -self.unrealized() >= self.margin_used():
            loss = min(self.margin_used(), max(self.cash + self.realized, 0.0))
            self.realized -= loss
            self.pos = 0.0
            self.avg = 0.0
            self.liquidated = True

    def close_all(self) -> None:
        if self.pos != 0.0:
            px = self.mid() * (1 - BASE_SPREAD * SPREAD_MULT / 2)
            direction = 1 if self.pos > 0 else -1
            self.realized += (px - self.avg) * abs(self.pos) * direction
            self.pos = 0.0
            self.avg = 0.0
            if self.cash + self.realized < 0.0:   # an account cannot lose more than it holds
                self.realized = -self.cash

    def report(self) -> EngineReport:
        eq = self.equity()
        loss = max(self.capital - eq, 0.0)
        return EngineReport(
            equity=eq, cash=self.cash, position=self.pos, unrealized=0.0 if self.liquidated else self.unrealized(),
            realized=self.realized, liquidated=self.liquidated, loss=loss,
            loss_pct=100.0 * loss / self.capital,
            orders_filled=self.filled, orders_rejected=self.rejected, orders_clamped=self.clamped_total,
        )
