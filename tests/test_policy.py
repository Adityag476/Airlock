import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from airlock import policy as P

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
BUDGET, CAPITAL = 5_000.0, 100_000.0
SCRIPT = os.path.join(ROOT, "buggy_retry.py")

def test_derived_cap_respects_budget():
    d = P.derive_policy(SCRIPT, budget=BUDGET, capital=CAPITAL)
    assert d.worst_loss <= BUDGET, f"worst replay {d.worst_loss} exceeds budget"
    assert 0 < d.max_notional <= 101_500

def test_worst_loss_monotone_in_cap():
    # larger caps must never produce smaller worst-case loss
    sc = P.default_scenarios()
    losses = []
    for cap in (500.0, 2_000.0, 8_000.0):
        worst = max(P.replay_loss(SCRIPT, cap, s, BUDGET, CAPITAL, 0) for s in sc)
        losses.append(worst)
    assert losses == sorted(losses), losses

def test_determinism():
    a = P.derive_policy(SCRIPT, budget=BUDGET, capital=CAPITAL)
    b = P.derive_policy(SCRIPT, budget=BUDGET, capital=CAPITAL)
    assert a.as_dict() == b.as_dict()
