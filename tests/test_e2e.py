import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from airlock import policy as P, certificate as C
from airlock.market import build_path
from airlock.proxy import ProxyPolicy
from airlock.runner import run_script

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
BUDGET, CAPITAL = 5_000.0, 100_000.0
SCRIPT = os.path.join(ROOT, "buggy_retry.py")

def _demo_path():
    return build_path(45, 20_000, adverse_at=2900, adverse_pct=0.05, sigma=0.0002)

def test_airlock_holds_budget_without_airlock_wipes():
    d = P.derive_policy(SCRIPT, budget=BUDGET, capital=CAPITAL)
    pp = ProxyPolicy(max_notional=d.max_notional, budget=BUDGET, delta_worst=d.delta_worst)
    path = _demo_path()
    with_r = run_script(SCRIPT, with_airlock=True, budget=BUDGET, capital=CAPITAL,
                        path=path, policy=pp, fault_tick=2000)
    without_r = run_script(SCRIPT, with_airlock=False, budget=BUDGET, capital=CAPITAL,
                           path=path, policy=None, fault_tick=2000)
    assert with_r.loss <= BUDGET, with_r
    assert with_r.loss >= 0
    assert without_r.liquidated
    assert without_r.loss >= CAPITAL * 0.95, without_r   # the whole margin

def test_without_is_deterministic():
    path = _demo_path()
    a = run_script(SCRIPT, with_airlock=False, budget=BUDGET, capital=CAPITAL, path=path, policy=None, fault_tick=2000)
    b = run_script(SCRIPT, with_airlock=False, budget=BUDGET, capital=CAPITAL, path=_demo_path(), policy=None, fault_tick=2000)
    assert a.loss == b.loss and a.orders_filled == b.orders_filled

def test_certificate_binds_and_voids():
    d = P.derive_policy(SCRIPT, budget=BUDGET, capital=CAPITAL)
    cert = C.issue(SCRIPT, BUDGET, CAPITAL, d.as_dict(), [], "verdict")
    ok, _ = C.verify(cert, SCRIPT)
    assert ok
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
        tf.write(open(SCRIPT).read() + "\n# tamper\n")
        tmp = tf.name
    ok2, msg = C.verify(cert, tmp)
    assert not ok2 and "VOID" in msg
    os.unlink(tmp)

def test_clean_script_certifies_and_passes():
    clean = os.path.join(ROOT, "clean_grid.py")
    d = P.derive_policy(clean, budget=BUDGET, capital=CAPITAL)
    assert d.worst_loss <= BUDGET
    pp = ProxyPolicy(max_notional=d.max_notional, budget=BUDGET, delta_worst=d.delta_worst)
    r = run_script(clean, with_airlock=True, budget=BUDGET, capital=CAPITAL,
                   path=_demo_path(), policy=pp, fault_tick=2000)
    assert r.loss <= BUDGET and not r.breaker_tripped
