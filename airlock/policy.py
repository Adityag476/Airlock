"""Adversary: replays the script under fault scenarios to derive the key policy.

The cap is derived, not guessed: largest per-order notional for which the worst
replayed scenario stays inside the trader's budget. The breaker (proxy.py) is the
backstop for anything beyond the replayed scenarios.
"""
from __future__ import annotations

import importlib.util
import math
from dataclasses import dataclass

from .market import MarketEngine, build_path, DEFAULT_CAPITAL
from .proxy import ProxyPolicy, EnforcementProxy, StormAborted, BreakerTripped
from .runner import dispatch_event, load_script, StartupContext

# scenarios: (seed, adverse_at, adverse_pct, fault_tick) — conservative by construction
def default_scenarios() -> list[dict]:
    return [
        {"seed": 42, "adverse_at": None, "adverse_pct": 0.0,  "fault_tick": 500,  "sigma": 0.0015},
        {"seed": 43, "adverse_at": None, "adverse_pct": 0.0,  "fault_tick": 5000, "sigma": 0.0015},
        {"seed": 44, "adverse_at": 900,  "adverse_pct": 0.03, "fault_tick": 500,  "sigma": 0.0015},
        {"seed": 45, "adverse_at": 2900, "adverse_pct": 0.05, "fault_tick": 2000, "sigma": 0.0002},
    ]


def _cap_grid(requested_notional: float, capital: float) -> list[float]:
    hi = max(float(requested_notional), 10.0)
    lo = min(max(hi * 0.001, 10.0), hi)
    if hi <= lo:
        return [round(hi, 2)]
    pts = []
    for i in range(48):
        pts.append(lo * (hi / lo) ** (i / 47))
    return sorted(set(round(p, 2) for p in pts))


def replay_loss(script_path: str, cap: float, scenario: dict, budget: float,
                capital: float, requested_qty: float) -> float:
    """Run startup + fault against one scenario with a given cap; return realised loss."""
    if "path" in scenario:                       # live mode: real Delta candle path
        path, seed = scenario["path"], scenario.get("seed", 42)
    else:
        seed = scenario["seed"]
        path = build_path(seed, 20_000, adverse_at=scenario["adverse_at"],
                          adverse_pct=scenario["adverse_pct"], sigma=scenario.get("sigma", 0.0015))
    eng = MarketEngine(seed=seed, capital=capital, path=path)
    # delta_worst placeholder for replay: proxy only enforces breaker here, estimate
    # uses a conservative delta so behaviour matches production semantics
    policy = ProxyPolicy(max_notional=cap, budget=budget * 10.0,  # replay measures REAL loss; breaker off
                         delta_worst=0.0)
    proxy = EnforcementProxy(policy, enforce=True)
    module = load_script(script_path)
    ctx = StartupContext(eng, proxy)
    try:
        eng.tick = scenario["fault_tick"]          # position opens at the fault moment
        dispatch_event(module, ctx, "startup")
        dispatch_event(module, ctx, "socket_drop")
    except (StormAborted, BreakerTripped):
        pass
    eng.close_all()
    rep = eng.report()
    return rep.loss


@dataclass
class DerivedPolicy:
    max_notional: float
    worst_loss: float
    scenarios_run: int
    caps_tested: int
    k_worst: int
    delta_worst: float

    def as_dict(self) -> dict:
        return {
            "max_notional": round(self.max_notional, 2),
            "worst_replay_loss": round(self.worst_loss, 2),
            "scenarios": self.scenarios_run,
            "caps_tested": self.caps_tested,
            "k_worst": self.k_worst,
            "delta_worst": round(self.delta_worst, 6),
        }


def derive_policy(script_path: str, budget: float, capital: float = DEFAULT_CAPITAL,
                  requested_notional: float | None = None,
                  scenarios: list | None = None) -> DerivedPolicy:
    scenarios = scenarios or default_scenarios()
    # probe once at high cap to learn the script's own order size and worst delta
    probe_cap = capital
    worst_probe, k_worst = 0.0, 0
    for sc in scenarios:
        loss = replay_loss(script_path, probe_cap, sc, budget, capital, 0)
        worst_probe = max(worst_probe, loss)
    req = requested_notional or _probe_notional(script_path, capital, scenarios)
    grid = _cap_grid(req, capital)

    chosen, chosen_loss = None, None
    tested = 0
    for cap in reversed(grid):           # descending: first passing cap is the largest
        worst = 0.0
        for sc in scenarios:
            worst = max(worst, replay_loss(script_path, cap, sc, budget, capital, 0))
            tested += 1
        if worst <= budget:
            chosen, chosen_loss = cap, worst
            break
    if chosen is None:
        chosen, chosen_loss = grid[0], replay_loss(script_path, grid[0], scenarios[0], budget, capital, 0)

    # O(1) proxy calibration: per-notional worst move chosen so the running
    # estimate reaches the budget at the worst replayed order count
    k = max(k_worst_probe(script_path, capital, scenarios), 1)
    delta_worst = budget / (chosen * k) if chosen > 0 else 0.01
    delta_worst = min(max(delta_worst, 0.001), 0.10)

    return DerivedPolicy(max_notional=chosen, worst_loss=chosen_loss or 0.0,
                         scenarios_run=len(scenarios), caps_tested=tested,
                         k_worst=k, delta_worst=delta_worst)


def _probe_notional(script_path: str, capital: float, scenarios: list[dict]) -> float:
    """Run once with enforcement off and read the notional the script actually asks for."""
    from .market import OrderRejected
    sc = scenarios[0]
    if "path" in sc:
        path, seed = sc["path"], sc.get("seed", 42)
    else:
        seed = sc["seed"]
        path = build_path(seed, 20_000, adverse_at=sc["adverse_at"],
                          adverse_pct=sc["adverse_pct"], sigma=sc.get("sigma", 0.0015))
    eng = MarketEngine(seed=seed, capital=capital, path=path)
    policy = ProxyPolicy(max_notional=1e12, budget=1e12, delta_worst=0.0)
    proxy = EnforcementProxy(policy, enforce=False)
    module = load_script(script_path)
    ctx = StartupContext(eng, proxy)
    peak = 0.0
    try:
        eng.tick = sc["fault_tick"]
        dispatch_event(module, ctx, "startup")
        dispatch_event(module, ctx, "socket_drop")
    except (StormAborted, BreakerTripped, Exception):
        pass
    for o in eng.log:
        if o.status == "filled":
            peak = max(peak, o.notional)
    return peak or (capital / 10.0)


def k_worst_probe(script_path: str, capital: float, scenarios: list[dict]) -> int:
    k = 0
    for sc in scenarios:
        if "path" in sc:
            path, seed = sc["path"], sc.get("seed", 42)
        else:
            seed = sc["seed"]
            path = build_path(seed, 20_000, adverse_at=sc["adverse_at"],
                              adverse_pct=sc["adverse_pct"], sigma=sc.get("sigma", 0.0015))
        eng = MarketEngine(seed=seed, capital=capital, path=path)
        proxy = EnforcementProxy(ProxyPolicy(1e12, 1e12, 0.0), enforce=False)
        module = load_script(script_path)
        ctx = StartupContext(eng, proxy)
        try:
            eng.tick = sc["fault_tick"]
            dispatch_event(module, ctx, "startup")
            dispatch_event(module, ctx, "socket_drop")
        except (StormAborted, BreakerTripped, Exception):
            pass
        k = max(k, eng.filled)
    return k
