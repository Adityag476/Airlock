import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient

from airlock import analyzer
from airlock.server import app

client = TestClient(app)


def test_offline_certify_gate_and_simulate():
    cert = client.post(
        "/api/certify",
        json={"preset": "buggy_retry", "budget": 5000, "capital": 100000, "live": False},
    )
    assert cert.status_code == 200
    cj = cert.json()
    assert cj["certificate"]["script_name"] == "buggy_retry.py"
    assert cj["policy"]["worst_replay_loss"] <= 5000
    assert len(cj["scenarios"]) == 4

    cap = cj["policy"]["max_notional"]
    g_pass = client.post(
        "/api/gate",
        json={"preset": "buggy_retry", "notional_inr": cap * 0.5, "budget": 5000, "capital": 100000, "live": False},
    ).json()
    assert g_pass["decision"] == "PASSED"

    g_clamp = client.post(
        "/api/gate",
        json={"preset": "buggy_retry", "notional_inr": 50000, "budget": 5000, "capital": 100000, "live": False},
    ).json()
    assert g_clamp["decision"] == "CLAMPED"

    g_block = client.post(
        "/api/gate",
        json={"preset": "buggy_retry", "notional_inr": 2000000, "budget": 5000, "capital": 100000, "live": False},
    ).json()
    assert g_block["decision"] == "BLOCKED"

    sim_with = client.post(
        "/api/simulate",
        json={"mode": "with", "preset": "buggy_retry", "budget": 5000, "capital": 100000, "live": False, "scenario": 3},
    )
    assert sim_with.status_code == 200
    sw = sim_with.json()
    assert sw["script"] == "buggy_retry.py"
    assert sw["budget_held"] is True
    assert sw["loss"] <= 5000
    assert len(sw["audit_events"]) > 0

    sim_without = client.post(
        "/api/simulate",
        json={"mode": "without", "preset": "buggy_retry", "budget": 5000, "capital": 100000, "live": False, "scenario": 3},
    )
    assert sim_without.status_code == 200
    swo = sim_without.json()
    assert swo["liquidated"] is True
    assert swo["loss"] > sw["loss"]

    audit = client.get("/api/audit?n=50").json()
    events = {e.get("event") for e in audit}
    assert "clamp" in events or "fill" in events


def test_verify_valid_and_voided():
    cert = client.post(
        "/api/certify",
        json={"preset": "clean_grid", "budget": 5000, "capital": 100000, "live": False},
    ).json()
    sha = cert["certificate"]["script_sha256"]

    ok = client.post("/api/verify", json={"preset": "clean_grid", "expected_sha256": sha}).json()
    assert ok["valid"] is True

    tampered = client.post(
        "/api/verify",
        json={"preset": "clean_grid", "source": "def on_event(ctx, event):\n    pass\n", "expected_sha256": sha},
    ).json()
    assert tampered["valid"] is False
    assert "VOID" in tampered["message"]


def test_refuses_bad_scripts_gracefully():
    for bad in ("def broken(", "exec('x')", "x = 1"):
        for ep in ("/api/analyze", "/api/certify", "/api/gate", "/api/simulate"):
            r = client.post(ep, json={"preset": "pasted", "source": bad, "live": False})
            assert r.status_code in (200, 422), (ep, r.status_code, r.text)
            if ep != "/api/analyze" or bad != "x = 1":
                if r.status_code == 422:
                    assert r.json()["refused"] is True


def test_missing_reduce_only_detected():
    src = (
        "def on_event(ctx, event):\n"
        "    ctx.set_leverage(10)\n"
        "    ctx.set_stop(2.0)\n"
        "    ctx.place_order(side='buy', qty=10)\n"
        "    ctx.place_order(side='sell', qty=10)\n"
    )
    findings = analyzer.analyze_source(src)
    assert any(f.kind == "MISSING_REDUCE_ONLY" for f in findings)
