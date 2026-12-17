"""Enforcement proxy: O(1) pre-trade counters, derived notional cap, budget breaker.

This is the production shape of Airlock's key policy: constant-memory checks on the
order path. The breaker is a deterministic rule — we say so in the deck.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass


class BreakerTripped(BaseException):
    """BaseException on purpose: a script's `except Exception: continue` cannot swallow it."""


class StormAborted(BaseException):
    """Safety valve: event exceeded the operation cap."""


@dataclass
class ProxyPolicy:
    max_notional: float        # derived per-order notional cap (INR)
    budget: float              # breaker threshold: estimated worst-case loss (INR)
    delta_worst: float         # conservative per-notional adverse move used for O(1) estimate
    max_ops_per_event: int = 200


class EnforcementProxy:
    def __init__(self, policy: ProxyPolicy, audit_path: str | None = None,
                 enforce: bool = True):
        self.policy = policy
        self.enforce = enforce
        self.audit_path = audit_path
        self.est_loss = 0.0
        self.notional_seen = 0.0
        self.orders_seen = 0
        self.tripped = False
        self.trip_order = None
        self._audit: list[dict] = []
        if audit_path:
            os.makedirs(os.path.dirname(audit_path) or ".", exist_ok=True)

    # ── pre-trade check (the whole hot path) ──────────────────
    def check(self, requested_notional: float) -> float:
        """Returns the allowed notional (possibly clamped). Raises BreakerTripped."""
        if not self.enforce:
            return requested_notional
        if self.tripped:
            raise BreakerTripped("breaker already tripped")
        allowed = min(requested_notional, self.policy.max_notional)
        # O(1) running estimate of worst-case loss if this order fills
        projected = self.est_loss + allowed * self.policy.delta_worst
        if projected > self.policy.budget:
            self.tripped = True
            self.trip_order = self.orders_seen + 1
            self._emit(event="breaker_trip",
                       detail=f"estimated worst-case loss {projected:,.0f} > budget "
                              f"{self.policy.budget:,.0f} at order {self.trip_order}")
            raise BreakerTripped("budget breaker")
        self.est_loss = projected
        self.notional_seen += allowed
        self.orders_seen += 1
        return allowed

    def note_fill(self, notional: float, fee: float) -> None:
        self._emit(event="fill", notional=round(notional, 2), fee=round(fee, 2),
                   est_worst=round(self.est_loss, 2))

    def note_reject(self, reason: str) -> None:
        self._emit(event="reject", reason=reason)

    def note_clamp(self, requested: float, allowed: float) -> None:
        self._emit(event="clamp", requested=round(requested, 2), allowed=round(allowed, 2))

    def summary(self) -> dict:
        return {
            "orders_seen": self.orders_seen,
            "est_worst_loss": round(self.est_loss, 2),
            "budget": self.policy.budget,
            "tripped": self.tripped,
            "trip_order": self.trip_order,
            "max_notional": self.policy.max_notional,
            "delta_worst": self.policy.delta_worst,
        }

    def _emit(self, **entry) -> None:
        entry["ts_ms"] = getattr(self, "clock_ms", None)  # sim clock attached by the runner
        self._audit.append(entry)
        if self.audit_path:
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
