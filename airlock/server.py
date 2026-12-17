"""Airlock — Round 2 hackathon server.

Live web app: Delta market data + Airlock's certification/gate/simulation journey.
Keys are held in process memory only and never written to disk.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import analyzer, certificate, policy as policy_mod
from .delta_api import DeltaClient, DeltaError, DEFAULT_BASE, FALLBACK_BASE
from .market import DEFAULT_CAPITAL
from . import livemodel
from .proxy import ProxyPolicy
from .runner import run_script

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
_default_runs = os.path.join(ROOT, "runs")
try:
    os.makedirs(_default_runs, exist_ok=True)
    RUNS = _default_runs
except OSError:
    RUNS = os.path.join(tempfile.gettempdir(), "airlock_runs")
    os.makedirs(RUNS, exist_ok=True)
BUDGET_DEFAULT, CAPITAL_DEFAULT = 5_000.0, DEFAULT_CAPITAL
FX_FALLBACK = 92.0

app = FastAPI(title="Airlock", version="0.2")

_lock = threading.Lock()
_session: dict = {"client": None, "base": None, "connected_at": None}
_cert_cache: dict = {}
_audit: list = []
_fx: dict = {"rate": FX_FALLBACK, "ts": 0.0, "live": False}

PRESETS = {
    "buggy_retry": "buggy_retry.py",
    "clean_grid": "clean_grid.py",
    "leverage_default": "leverage_default.py",
}


def _script_path(preset: str) -> str:
    name = PRESETS.get(preset, preset if preset.endswith(".py") else "buggy_retry.py")
    if not os.path.isabs(name):
        name = os.path.join(SCRIPTS, os.path.basename(name))
    if not os.path.exists(name):
        name = os.path.join(SCRIPTS, "buggy_retry.py")
    return name


def _load_source(preset: str | None, source: str | None) -> tuple[str, str]:
    """Returns (path_or_temp, source_text). Judge may paste their own script."""
    if source is not None and source.strip():
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
        path = os.path.join(RUNS, f"pasted_{digest}.py")
        if not os.path.exists(path):
            os.makedirs(RUNS, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(source)
        return path, source
    if source is not None and not source.strip():
        raise ValueError("script is empty — paste Python code or choose a preset")
    path = _script_path(preset or "buggy_retry")
    with open(path, encoding="utf-8") as f:
        return path, f.read()


def _calib(live: bool = True) -> dict:
    if live:
        return livemodel.calibrate()
    return livemodel._synthetic()


def _validate_inputs(budget: float, capital: float) -> None:
    if budget <= 0 or capital <= 0:
        raise ValueError("budget and capital must both be positive")
    if budget < 10:
        raise ValueError("budget must be at least ₹10")


def _certify(path: str, source: str, budget: float, capital: float, live: bool) -> dict:
    _validate_inputs(budget, capital)
    calib = _calib(live)
    script_hash = certificate.sha256_file(path)
    key = (script_hash, budget, capital, live, calib.get("fetched_at", 0.0) if live else 0.0)
    if key in _cert_cache:
        return _cert_cache[key]
    t0 = time.time()
    findings = analyzer.analyze_source(source, path)
    verdict_text = analyzer.verdict(findings, analyzer.find_leverage(source))
    scenarios = livemodel.scenarios(calib) if live else livemodel.offline_scenarios()
    derived = policy_mod.derive_policy(path, budget=budget, capital=capital,
                                       scenarios=scenarios)
    cert = certificate.issue(path, budget, capital, derived.as_dict(), findings, verdict_text)
    out = {
        "policy": derived.as_dict(),
        "certificate": json.loads(cert.to_json()),
        "findings": [{"kind": f.kind, "line": f.line, "message": f.message,
                      "severity": f.severity} for f in findings],
        "verdict": verdict_text,
        "calibration": {k: calib[k] for k in
                        ("source", "symbol", "price", "delta_worst", "jump_pct",
                         "candles", "adverse_5m_worst", "adverse_5m_p95", "fetched_at")
                        if k in calib},
        "scenarios": [{"index": i, "name": sc["name"]} for i, sc in enumerate(scenarios)],
        "took_ms": int((time.time() - t0) * 1000),
        "proxy_delta": calib["delta_worst"] if live else derived.delta_worst,
        "_derived": derived, "_calib": calib, "_findings": findings,
        "_verdict": verdict_text, "_scenarios": scenarios,
    }
    if len(_cert_cache) > 40:
        _cert_cache.clear()
    _cert_cache[key] = out
    return out


def _refusal_response(err: Exception) -> JSONResponse:
    if isinstance(err, analyzer.Unanalysable):
        return JSONResponse({"refused": True, "reason": str(err),
                             "verdict": "refused — Airlock does not certify what it cannot analyse"},
                            status_code=422)
    if isinstance(err, SyntaxError):
        return JSONResponse({"refused": True, "reason": f"syntax error (line {err.lineno}): {err.msg}",
                             "verdict": "refused — the script does not parse"},
                            status_code=422)
    return JSONResponse({"refused": True, "reason": str(err),
                         "verdict": "refused — script could not be certified"},
                        status_code=422)


def _fx_rate() -> float:
    if time.time() - _fx["ts"] < 300:
        return _fx["rate"]
    try:
        import urllib.request
        with urllib.request.urlopen("https://open.er-api.com/v6/latest/USDT", timeout=6) as r:
            data = json.loads(r.read())
        _fx.update(rate=float(data["rates"]["INR"]), ts=time.time(), live=True)
    except Exception:
        _fx["ts"] = time.time()
        _fx["live"] = False
    return _fx["rate"]


# ── pages & market ───────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(ROOT, "dashboard.html"), encoding="utf-8") as f:
        return f.read()


@app.get("/api/price")
def price():
    c = _calib(True)
    return {"source": c["source"], "symbol": c["symbol"], "price": c["price"],
            "fetched_at": c["fetched_at"], "candles": c["candles"]}


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/bootstrap")
def bootstrap(live: bool = True):
    calib = _calib(live)
    scenarios = livemodel.scenarios(calib) if live else livemodel.offline_scenarios()
    return {
        "market": {k: calib.get(k) for k in
                   ("source", "symbol", "price", "delta_worst", "jump_pct",
                    "candles", "adverse_5m_worst", "adverse_5m_p95", "fetched_at")},
        "presets": list(PRESETS.keys()),
        "scenarios": [{"index": i, "name": sc["name"]} for i, sc in enumerate(scenarios)],
        "defaults": {"budget": BUDGET_DEFAULT, "capital": CAPITAL_DEFAULT},
        "fx": {"rate": _fx_rate(), "live": _fx["live"]},
        "session": {"connected": _session["client"] is not None, "base": _session["base"]},
        "instructions": "paste your Delta API key to enable live order sending",
    }


@app.get("/api/script")
def get_script(preset: str = "buggy_retry"):
    path = _script_path(preset)
    with open(path, encoding="utf-8") as f:
        return {"preset": preset, "script": os.path.basename(path), "source": f.read()}


@app.get("/api/candles")
def candles(n: int = 96):
    calib = _calib(True)
    path = calib["path"]
    step = max(len(path) // n, 1)
    sampled = path[::step][:n]
    return {"source": calib["source"], "closes": [round(p, 2) for p in sampled]}


# ── the journey ──────────────────────────────────────────────
def _append_audit(*entries: dict) -> None:
    with _lock:
        _audit.extend(entries)
        if len(_audit) > 600:
            del _audit[:-400]


@app.post("/api/analyze")
async def analyze(req: Request):
    body = await req.json()
    try:
        path, source = _load_source(body.get("preset"), body.get("source"))
        findings = analyzer.analyze_source(source, path)
        verdict_text = analyzer.verdict(findings, analyzer.find_leverage(source))
        return {"findings": [{"kind": f.kind, "line": f.line, "message": f.message,
                              "severity": f.severity} for f in findings],
                "verdict": verdict_text, "script": os.path.basename(path),
                "sha256": certificate.sha256_file(path)}
    except (analyzer.Unanalysable, SyntaxError, ValueError) as e:
        return _refusal_response(e)


@app.post("/api/verify")
async def verify_cert(req: Request):
    body = await req.json()
    expected = (body.get("expected_sha256") or "").strip()
    try:
        path, _ = _load_source(body.get("preset"), body.get("source"))
    except ValueError as e:
        return {"valid": False, "current_sha256": "", "message": str(e)}
    current = certificate.sha256_file(path)
    valid = bool(expected) and current == expected
    msg = (
        "certificate valid — script hash matches"
        if valid
        else "certificate VOID — script hash changed since certification"
    )
    return {"valid": valid, "current_sha256": current, "expected_sha256": expected, "message": msg}


@app.post("/api/certify")
async def certify(req: Request):
    body = await req.json()
    try:
        budget = float(body.get("budget", BUDGET_DEFAULT))
        capital = float(body.get("capital", CAPITAL_DEFAULT))
        live = bool(body.get("live", True))
        path, source = _load_source(body.get("preset"), body.get("source"))
        out = _certify(path, source, budget, capital, live)
    except (analyzer.Unanalysable, SyntaxError, ValueError, TypeError) as e:
        return _refusal_response(e)
    except Exception as e:
        return _refusal_response(e)
    pub = {k: v for k, v in out.items() if not k.startswith("_")}
    pub["budget"], pub["capital"], pub["live"] = budget, capital, live
    _append_audit({"ts": int(time.time()), "event": "certify",
                   "script": os.path.basename(path),
                   "budget": budget, "cap": out["policy"]["max_notional"],
                   "source": out["calibration"]["source"]})
    return pub


@app.post("/api/simulate")
async def simulate(req: Request):
    body = await req.json()
    mode = body.get("mode", "with")
    try:
        budget = float(body.get("budget", BUDGET_DEFAULT))
        capital = float(body.get("capital", CAPITAL_DEFAULT))
        live = bool(body.get("live", True))
        path, source = _load_source(body.get("preset"), body.get("source"))
        out = _certify(path, source, budget, capital, live)
    except (analyzer.Unanalysable, SyntaxError, ValueError, TypeError) as e:
        return _refusal_response(e)
    except Exception as e:
        return _refusal_response(e)
    calib = out["_calib"]
    scenarios = out["_scenarios"]
    sc = scenarios[int(body.get("scenario", 2)) % len(scenarios)]
    pp = ProxyPolicy(max_notional=out["policy"]["max_notional"], budget=budget,
                     delta_worst=out["proxy_delta"])
    audit_file = os.path.join(RUNS, "server.live.audit.jsonl")
    if mode == "with" and os.path.exists(audit_file):
        os.remove(audit_file)
    try:
        res = run_script(path, with_airlock=(mode == "with"), budget=budget, capital=capital,
                         path=sc["path"], policy=pp, fault_tick=sc["fault_tick"],
                         audit_path=audit_file if mode == "with" else None)
    except Exception as e:
        return _refusal_response(e)
    d = res.as_dict()
    d["scenario"] = sc["name"]
    d["market_source"] = calib["source"]
    now_ts = int(time.time())
    new_entries = [{"ts": now_ts, "event": f"simulate:{mode}",
                    "loss": round(res.loss), "liquidated": res.liquidated,
                    "scenario": sc["name"]}]
    if mode == "with" and res.audit_events:
        for ev in res.audit_events:
            new_entries.append({"ts": now_ts, "sim": True, **ev})
    _append_audit(*new_entries)
    return d


def _gate_logic(body: dict) -> dict:
    """The pre-trade gate: judge's order vs the derived policy. Changes with input."""
    requested = float(body.get("notional_inr", 0))
    budget = float(body.get("budget", BUDGET_DEFAULT))
    capital = float(body.get("capital", CAPITAL_DEFAULT))
    live = bool(body.get("live", True))
    path, source = _load_source(body.get("preset"), body.get("source"))
    out = _certify(path, source, budget, capital, live)
    cap = out["policy"]["max_notional"]
    delta = out["proxy_delta"]
    single_order_risk = requested * delta
    if requested <= 0:
        decision, allowed, reason = "INVALID", 0.0, "order must be positive"
    elif single_order_risk > budget:
        decision, allowed, reason = "BLOCKED", 0.0, (
            f"one order at this size can lose ₹{single_order_risk:,.0f} at the live "
            f"worst-5m move ({delta:.2%}) — more than your entire ₹{budget:,.0f} budget")
    elif requested > cap:
        decision, allowed, reason = "CLAMPED", cap, (
            f"₹{requested:,.0f} exceeds the derived cap ₹{cap:,.0f} — "
            f"resized so a full retry loop stays inside the budget")
    else:
        decision, allowed, reason = "PASSED", requested, (
            f"within the derived cap ₹{cap:,.0f}; worst replay of this script "
            f"stays at ₹{out['policy']['worst_replay_loss']:,.0f} ≤ budget")
    result = {"decision": decision, "requested": requested, "allowed": round(allowed, 2),
              "cap": cap, "budget": budget, "delta_worst": delta,
              "single_order_risk": round(single_order_risk, 2), "reason": reason,
              "verdict": out["verdict"]}
    with _lock:
        _audit.append({"ts": int(time.time()), "event": f"gate:{decision.lower()}",
                       "requested": requested, "allowed": round(allowed, 2)})
    return result


@app.post("/api/gate")
async def gate(req: Request):
    body = await req.json()
    try:
        return _gate_logic(body)
    except (analyzer.Unanalysable, SyntaxError, ValueError, TypeError) as e:
        return _refusal_response(e)
    except Exception as e:
        return _refusal_response(e)


# ── Delta session (keys in memory only) ──────────────────────
BASES = {"india": DEFAULT_BASE, "global": FALLBACK_BASE,
         "testnet": "https://cdn-ind.testnet.deltaex.org"}


@app.post("/api/delta/session")
async def delta_session(req: Request):
    body = await req.json()
    key = (body.get("api_key") or "").strip()
    secret = (body.get("api_secret") or "").strip()
    base = BASES.get(body.get("base", "india"), DEFAULT_BASE)
    if not key or not secret:
        return JSONResponse({"ok": False, "error": "api_key and api_secret are required"},
                            status_code=400)
    client = DeltaClient(base=base, api_key=key, api_secret=secret)
    try:
        balances = client.balances()
        me = None
        try:
            me = client.me()
        except DeltaError:
            pass
    except DeltaError as e:
        return JSONResponse({"ok": False, "error": e.code, "detail": e.detail},
                            status_code=400)
    _session.update(client=client, base=base, connected_at=time.time())
    # market data follows the account's host when possible
    try:
        probe = DeltaClient(base=base)
        probe.ticker("BTCUSD")
        livemodel.set_client(probe)
    except Exception:
        pass
    with _lock:
        _audit.append({"ts": int(time.time()), "event": "session:connected", "base": base})
    return {"ok": True, "base": base, "balances": balances, "me": me,
            "fx_rate": _fx_rate()}


@app.delete("/api/delta/session")
def delta_logout():
    _session.update(client=None, base=None, connected_at=None)
    livemodel.set_client(DeltaClient(DEFAULT_BASE))
    return {"ok": True}


@app.get("/api/delta/account")
def delta_account():
    c = _session["client"]
    if c is None:
        return JSONResponse({"connected": False}, status_code=400)
    try:
        return {"connected": True, "base": _session["base"],
                "balances": c.balances(), "positions": c.positions(),
                "open_orders": c.open_orders(), "fx_rate": _fx_rate()}
    except DeltaError as e:
        return JSONResponse({"connected": True, "error": e.code, "detail": e.detail},
                            status_code=400)


@app.post("/api/delta/order")
async def delta_order(req: Request):
    """Gate first, then (if allowed) send a real far-from-market limit order."""
    c = _session["client"]
    if c is None:
        return JSONResponse({"sent": False, "error": "no_session",
                             "message": "connect a Delta API key first"}, status_code=400)
    body = await req.json()
    requested = float(body.get("notional_inr", 0))
    side = body.get("side", "buy")
    budget = float(body.get("budget", BUDGET_DEFAULT))
    capital = float(body.get("capital", CAPITAL_DEFAULT))
    live = bool(body.get("live", True))

    # 1) Airlock gate
    try:
        g = _gate_logic({"notional_inr": requested, "budget": budget,
                         "capital": capital, "live": live,
                         "preset": body.get("preset"), "source": body.get("source")})
    except (analyzer.Unanalysable, SyntaxError, ValueError, TypeError) as e:
        return _refusal_response(e)
    if g["decision"] in ("BLOCKED", "INVALID"):
        _append_audit({"ts": int(time.time()), "event": "order:blocked",
                       "requested": requested})
        return {"sent": False, "gate": g,
                "message": "Airlock blocked this order before it reached Delta"}

    # 2) map to contracts on the live product
    try:
        products = c.products()
        prod = next(p for p in products
                    if p.get("contract_type") == "perpetual_futures"
                    and p.get("symbol") == (body.get("symbol") or "BTCUSD"))
        price = float(c.ticker(prod["symbol"]).get("close") or 0)
        contract_value = float(prod.get("contract_value") or 1)
        tick = float(prod.get("tick_size") or 0.5)
    except (DeltaError, StopIteration, Exception) as e:
        return JSONResponse({"sent": False, "error": "product_lookup", "detail": str(e)},
                            status_code=400)

    rate = _fx_rate()
    allowed_usd = g["allowed"] / rate
    notional_per_contract = contract_value * price
    size = int(allowed_usd / notional_per_contract) if notional_per_contract > 0 else 0
    if size < 1:
        return {"sent": False, "gate": g,
                "message": f"allowed size rounds to 0 contracts at ₹{rate:.2f}/USDT — "
                           f"increase the order or the budget"}

    # 3) safety: always 50% away from market so it cannot fill during the demo
    if side == "buy":
        safety_price = round(price * 0.5 / tick) * tick
    else:
        safety_price = round(price * 1.5 / tick) * tick
    try:
        order = c.place_limit(prod["id"], size, side, f"{safety_price:g}")
    except DeltaError as e:
        return JSONResponse({"sent": False, "gate": g, "error": e.code,
                             "detail": e.detail}, status_code=400)
    with _lock:
        _audit.append({"ts": int(time.time()), "event": "order:sent",
                       "size": size, "price": safety_price,
                       "gate": g["decision"]})
    return {"sent": True, "gate": g, "order": order, "size": size,
            "safety_price": safety_price, "mark": price,
            "message": (f"sent {size} contracts @ {safety_price:g} "
                        f"(50% from mark {price:g} — cannot fill during the demo); "
                        f"gate: {g['decision'].lower()}"
                        + (" and resized" if g["decision"] == "CLAMPED" else ""))}


@app.post("/api/delta/order/{order_id}/cancel")
async def delta_cancel(order_id: str, product_id: int | None = None, product_symbol: str | None = None):
    c = _session["client"]
    if c is None:
        return JSONResponse({"ok": False, "error": "no_session"}, status_code=400)
    if product_id is None and product_symbol is None:
        try:
            match = next((o for o in c.open_orders() if str(o.get("id")) == str(order_id)), None)
            if match:
                product_id = match.get("product_id")
                product_symbol = match.get("product_symbol")
        except DeltaError:
            pass
    try:
        r = c.cancel_order(order_id, product_id=product_id, product_symbol=product_symbol)
    except DeltaError as e:
        return JSONResponse({"ok": False, "error": e.code, "detail": e.detail},
                            status_code=400)
    _append_audit({"ts": int(time.time()), "event": "order:cancelled", "id": order_id})
    return {"ok": True, "result": r}


@app.get("/api/audit")
def audit_tail(n: int = 120):
    with _lock:
        return _audit[-n:]


@app.delete("/api/audit")
def audit_clear():
    with _lock:
        _audit.clear()
    return {"ok": True}
