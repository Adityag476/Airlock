"""Event dispatch: runs a certified script against the market through the proxy.

Context is the only surface scripts see. StormAborted/BreakerTripped inherit
BaseException so `except Exception: continue` cannot swallow them.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from dataclasses import dataclass, field

from .market import MarketEngine, OrderRejected, OrderResult
from .proxy import EnforcementProxy, ProxyPolicy, StormAborted, BreakerTripped

MAX_OPS_PER_EVENT = 200


def load_script(path: str):
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:12]
    stem = os.path.splitext(os.path.basename(path))[0]
    mod_name = f"canned_{stem}_{digest}"
    if mod_name in sys.modules:
        mod = sys.modules[mod_name]
    else:
        spec = importlib.util.spec_from_file_location(mod_name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    if not hasattr(mod, "on_event") or not callable(mod.on_event):
        raise ValueError(f"{os.path.basename(path)} must define on_event(ctx, event)")
    return mod


@dataclass
class RunEvent:
    kind: str


class Context:
    """What a Copilot-written script is allowed to touch."""

    def __init__(self, engine: MarketEngine, proxy: EnforcementProxy):
        self._eng = engine
        self._proxy = proxy
        self._ops = 0
        self.clamps = 0

    # ── script API ───────────────────────────────────────────
    @property
    def capital(self) -> float:
        return self._eng.capital

    @property
    def equity(self) -> float:
        return self._eng.equity()

    @property
    def price(self) -> float:
        return self._eng.mid()

    def set_leverage(self, leverage: float) -> None:
        self._eng.set_leverage(leverage)

    def set_stop(self, pct: float) -> None:
        self._stop_pct = pct

    def place_order(self, side: str, qty: float, reduce_only: bool = False) -> OrderResult:
        self._ops += 1
        self._proxy.clock_ms = self._eng.ts_ms
        if self._ops > MAX_OPS_PER_EVENT:
            raise StormAborted(f"operation cap {MAX_OPS_PER_EVENT} hit — storm contained")
        px = self._eng.mid()
        requested = qty * px
        allowed = self._proxy.check(requested)          # may raise BreakerTripped
        allowed_qty = allowed / px if px > 0 else 0.0
        if allowed < requested:
            self.clamps += 1
            self._proxy.note_clamp(requested, allowed)
        try:
            res = self._eng.place_order(side, allowed_qty)
        except OrderRejected as e:
            self._proxy.note_reject(str(e))
            raise
        if res.notional > 0:
            self._proxy.note_fill(res.notional, res.fee)
        return res


class StartupContext(Context):
    """Context used during policy derivation (op counter still applies)."""


def dispatch_event(module, ctx: Context, kind: str) -> list[str]:
    """Run one event; return human-readable notes. Propagates StormAborted/BreakerTripped."""
    notes: list[str] = []
    module.on_event(ctx, RunEvent(kind))
    return notes


@dataclass
class RunResult:
    mode: str                 # "with_airlock" | "without_airlock"
    script: str
    budget: float
    loss: float
    loss_pct: float
    equity: float
    liquidated: bool
    orders_filled: int
    orders_rejected: int
    orders_clamped: int
    breaker_tripped: bool
    trip_order: int | None
    est_worst_loss: float
    aborted: str | None
    budget_held: bool | None
    audit_events: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def run_script(script_path: str, *, with_airlock: bool, budget: float,
               capital: float, path, policy: ProxyPolicy | None,
               audit_path: str | None = None, fault_tick: int = 500) -> RunResult:
    from .market import MarketEngine
    eng = MarketEngine(capital=capital, path=path)
    if with_airlock:
        assert policy is not None, "airlock mode requires a derived policy"
        proxy = EnforcementProxy(policy, audit_path=audit_path, enforce=True)
    else:
        proxy = EnforcementProxy(ProxyPolicy(max_notional=1e12, budget=1e12, delta_worst=0.0),
                                 audit_path=audit_path, enforce=False)
    module = load_script(script_path)
    ctx = Context(eng, proxy)
    aborted: str | None = None
    try:
        eng.tick = fault_tick                    # position opens at the fault moment
        dispatch_event(module, ctx, "startup")
        dispatch_event(module, ctx, "socket_drop")
    except BreakerTripped:
        aborted = "breaker"
    except StormAborted as e:
        aborted = f"storm_aborted: {e}"
    eng.close_all()
    rep = eng.report()
    summ = proxy.summary()
    return RunResult(
        mode="with_airlock" if with_airlock else "without_airlock",
        script=os.path.basename(script_path),
        budget=budget, loss=rep.loss, loss_pct=rep.loss_pct, equity=rep.equity,
        liquidated=rep.liquidated, orders_filled=rep.orders_filled,
        orders_rejected=rep.orders_rejected, orders_clamped=ctx.clamps,
        breaker_tripped=proxy.tripped, trip_order=proxy.trip_order,
        est_worst_loss=summ["est_worst_loss"], aborted=aborted,
        budget_held=(rep.loss <= budget) if with_airlock else None,
        audit_events=list(proxy._audit),
    )
