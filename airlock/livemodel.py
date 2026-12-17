"""Live calibration: the adversary's parameters come from Delta's real candles.

This is the 'AI on live market data' layer — every certification reads the last
48h of BTCUSD 5m candles and derives:
  * delta_worst   — worst adverse 5m move x3 (simulator inflation), for the O(1) proxy
  * stress jump   — p95 adverse move x4, injected into the worst replay scenario
  * sim path      — the actual 48h price history, interpolated, as the replay base
Falls back to a seeded synthetic path when the network is unavailable.
"""
from __future__ import annotations

import time

from .delta_api import DeltaClient, DeltaError, DEFAULT_BASE, FALLBACK_BASE
from .market import build_path

TTL = 60.0
_cache: dict = {}
_client = DeltaClient(DEFAULT_BASE)


def set_client(client: DeltaClient) -> None:
    global _client
    _client = client
    _cache.clear()


def get_client() -> DeltaClient:
    return _client


def _interp(path: list[float], n: int = 20_000) -> list[float]:
    """Linearly resample a candle close path to n ticks."""
    if len(path) == n:
        return path
    if len(path) < 2:
        return path * n
    out = []
    for i in range(n):
        pos = i * (len(path) - 1) / (n - 1)
        lo = int(pos)
        hi = min(lo + 1, len(path) - 1)
        frac = pos - lo
        out.append(path[lo] * (1 - frac) + path[hi] * frac)
    return out


def _synthetic() -> dict:
    path = build_path(45, 20_000, adverse_at=16_000, adverse_pct=0.05, sigma=0.0015)
    return {
        "source": "offline-fallback", "symbol": "BTCUSD", "price": 100.0,
        "delta_worst": 0.0115, "jump_pct": 0.05, "path": path,
        "candles": 0, "fetched_at": 0.0, "adverse_5m_worst": 0.0115,
    }


def calibrate(symbol: str = "BTCUSD", force: bool = False) -> dict:
    now = time.time()
    if not force and _cache.get("data") and now - _cache["ts"] < TTL:
        return _cache["data"]
    try:
        t = _client.ticker(symbol)
        price = float(t.get("close") or t.get("mark_price") or t.get("ltp") or 0)
        raw = _client.candles(symbol, resolution="5m", start=int(now) - 172_800)
        closes = [float(c["close"]) for c in reversed(raw)]      # chronological
        if len(closes) < 50:
            raise DeltaError("too_few_candles", str(len(closes)))
        # adverse 5m move: close-to-close worst drop
        adv = [(closes[i - 1] - closes[i]) / closes[i - 1]
               for i in range(1, len(closes)) if closes[i - 1] > 0]
        worst5m = max(adv) if adv else 0.01
        adv_sorted = sorted(adv)
        p95 = adv_sorted[int(0.95 * (len(adv_sorted) - 1))] if adv_sorted else 0.01
        delta_worst = min(max(worst5m * 3.0, 0.005), 0.10)      # inflated, clamped
        jump_pct = min(max(p95 * 4.0, 0.01), 0.08)
        sim_path = _interp(closes)
        scale = 100.0 / sim_path[0]                 # reference scale; % moves unchanged
        sim_path = [p * scale for p in sim_path]
        data = {
            "source": "delta-live", "symbol": symbol, "price": price,
            "delta_worst": round(delta_worst, 6), "jump_pct": round(jump_pct, 6),
            "path": sim_path, "candles": len(closes),
            "fetched_at": now, "adverse_5m_worst": round(worst5m, 6),
            "adverse_5m_p95": round(p95, 6),
        }
    except Exception:
        data = _synthetic()
    _cache.update({"data": data, "ts": now})
    return data


def scenarios(calib: dict) -> list[dict]:
    """Replay scenarios: the real 48h path (+ injected stress variants)."""
    base = calib["path"]
    jump = calib["jump_pct"]

    def with_jump(after_tick: int, pct: float) -> list[float]:
        p = list(base)
        for i in range(after_tick, len(p)):
            p[i] *= (1.0 - pct)
        return p

    fault_a, fault_b = 16_000, 12_000
    return [
        {"name": "live path, fault 80%", "path": base, "fault_tick": fault_a},
        {"name": "live path, fault 60%", "path": base, "fault_tick": fault_b},
        {"name": f"live + {jump:.1%} stress jump", "path": with_jump(fault_a + 400, jump),
         "fault_tick": fault_a},
        {"name": f"live + {2 * jump:.1%} stress jump", "path": with_jump(fault_b + 300, 2 * jump),
         "fault_tick": fault_b},
    ]


def offline_scenarios() -> list[dict]:
    """Deterministic synthetic scenarios — used by tests and when offline."""
    from .policy import default_scenarios
    out = []
    for idx, sc in enumerate(default_scenarios()):
        s = dict(sc)
        s["path"] = build_path(
            s["seed"], 20_000,
            adverse_at=s["adverse_at"],
            adverse_pct=s["adverse_pct"],
            sigma=s.get("sigma", 0.0015),
        )
        pct = s.get("adverse_pct", 0.0)
        s["name"] = (
            f"offline stress -{pct:.0%}" if pct > 0
            else f"offline baseline #{idx + 1}"
        )
        out.append(s)
    return out
