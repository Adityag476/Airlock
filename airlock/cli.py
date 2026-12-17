"""Airlock CLI: certify -> run -> demo. Everything deterministic and reproducible."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import analyzer, certificate, policy as policy_mod
from .market import build_path, DEFAULT_CAPITAL
from .proxy import ProxyPolicy
from .runner import run_script

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RUNS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runs")
INR = "\u20b9"


def money(x: float) -> str:
    return f"{INR}{x:,.0f}"


def cmd_certify(args) -> int:
    findings = analyzer.analyze_file(args.script)
    leverage = _find_leverage(args.script)
    verdict_text = analyzer.verdict(findings, leverage)
    print(f"\ncertify: {args.script}")
    print(f"  findings: {len(findings)}")
    for f in findings:
        print(f"    [{f.severity}] {f.kind} (line {f.line}): {f.message}")
    print(f"  blast radius: {verdict_text}")

    derived = policy_mod.derive_policy(args.script, budget=args.budget, capital=args.capital)
    print(f"  derived policy: max notional {money(derived.max_notional)} | "
          f"worst replay {money(derived.worst_loss)} vs budget {money(args.budget)} "
          f"({derived.caps_tested} cap x scenario replays)")
    print(f"  proxy calibration: delta_worst={derived.delta_worst:.4f}, k_worst={derived.k_worst}")

    cert = certificate.issue(args.script, args.budget, args.capital,
                             derived.as_dict(), findings, verdict_text)
    out = args.out or os.path.join(RUNS, os.path.basename(args.script).replace(".py", "") + ".cert.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cert.save(out)
    print(f"  certificate: {out}")
    print(f"  script sha256: {cert.script_sha256[:16]}…  (bound; edits void it)\n")
    return 0


def cmd_verify(args) -> int:
    cert = certificate.Certificate.load(args.cert)
    ok, msg = certificate.verify(cert, args.script)
    print(("OK  " if ok else "FAIL") + " " + msg)
    return 0 if ok else 1


def cmd_run(args) -> int:
    cap = build_path(args.seed, 20_000, adverse_at=args.adverse_at,
                     adverse_pct=args.adverse_pct, sigma=args.sigma)
    if args.airlock:
        findings = analyzer.analyze_file(args.script)
        derived = policy_mod.derive_policy(args.script, budget=args.budget, capital=args.capital)
        pp = ProxyPolicy(max_notional=derived.max_notional, budget=args.budget,
                         delta_worst=derived.delta_worst)
        audit = os.path.join(RUNS, f"{os.path.basename(args.script)}.{args.mode}.audit.jsonl")
        if os.path.exists(audit):
            os.remove(audit)
        res = run_script(args.script, with_airlock=True, budget=args.budget,
                         capital=args.capital, path=cap, policy=pp, audit_path=audit,
                         fault_tick=args.fault_tick)
        print(f"audit: {audit}")
    else:
        res = run_script(args.script, with_airlock=False, budget=args.budget,
                         capital=args.capital, path=cap, policy=None,
                         fault_tick=args.fault_tick)
    _print_result(res)
    return 0


def cmd_demo(args) -> int:
    script = args.script
    budget, capital = args.budget, args.capital
    # fixed demo scenario: the stress path (deterministic, identical for both modes)
    seed, adverse_at, adverse_pct, fault_tick, sigma = 45, 2900, 0.05, 2000, 0.0002
    cap_path = build_path(seed, 20_000, adverse_at=adverse_at, adverse_pct=adverse_pct, sigma=sigma)

    print("=" * 72)
    print("AIRLOCK DEMO — the 2 a.m. story, from slide 4")
    print("=" * 72)

    print(f"\n[1] certify {script} (budget {money(budget)}, capital {money(capital)})")
    findings = analyzer.analyze_file(script)
    leverage = _find_leverage(script)
    for f in findings:
        print(f"    ! {f.kind}: {f.message}")
    print(f"    verdict: {analyzer.verdict(findings, leverage)}")

    derived = policy_mod.derive_policy(script, budget=budget, capital=capital)
    print(f"    derived: max notional {money(derived.max_notional)} "
          f"(requested {money(_probe_req(script, capital))}) | "
          f"worst replay {money(derived.worst_loss)} <= budget {money(budget)} "
          f"| {derived.caps_tested} replays")

    cert = certificate.issue(script, budget, capital, derived.as_dict(), findings,
                             analyzer.verdict(findings, leverage))
    cert_path = os.path.join(RUNS, "demo.cert.json")
    os.makedirs(RUNS, exist_ok=True)
    cert.save(cert_path)
    print(f"    certificate bound to sha256 {cert.script_sha256[:16]}…")

    print("\n[2] WITH Airlock — same stress path, key enforced")
    pp = ProxyPolicy(max_notional=derived.max_notional, budget=budget,
                     delta_worst=derived.delta_worst)
    audit = os.path.join(RUNS, "demo.with_airlock.audit.jsonl")
    if os.path.exists(audit):
        os.remove(audit)
    with_res = run_script(script, with_airlock=True, budget=budget, capital=capital,
                          path=cap_path, policy=pp, audit_path=audit, fault_tick=fault_tick)
    _print_result(with_res)
    print(f"    audit: {audit}")

    print("\n[3] WITHOUT Airlock — identical path, no cap, no breaker")
    without_res = run_script(script, with_airlock=False, budget=budget, capital=capital,
                             path=cap_path, policy=None, fault_tick=fault_tick)
    _print_result(without_res)

    print("\n[4] false-positive control — the clean script must pass untouched")
    clean = os.path.join(os.path.dirname(script), "clean_grid.py")
    if os.path.exists(clean):
        cf = analyzer.analyze_file(clean)
        print(f"    findings on clean_grid.py: {len(cf)} "
              f"({'none — no false positives' if not cf else ', '.join(f.kind for f in cf)})")
        cderived = policy_mod.derive_policy(clean, budget=budget, capital=capital)
        print(f"    still certified: max notional {money(cderived.max_notional)}, "
              f"worst replay {money(cderived.worst_loss)}")

    print("\n[5] integrity — tamper with the script and the certificate must void")
    import tempfile, shutil
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as tf:
        shutil.copy(script, tf.name)
        tampered = tf.name
    with open(tampered, "a") as f:
        f.write("\n# one-line 'optimisation' after certification\n")
    ok, msg = certificate.verify(cert, tampered)
    print(f"    {'OK' if not ok else 'FAIL'} — {msg}")
    os.unlink(tampered)

    print("\n" + "=" * 72)
    held = with_res.loss <= budget
    print(f"BUDGET HELD: {'YES' if held else 'NO'} — "
          f"with Airlock {money(with_res.loss)} vs budget {money(budget)}; "
          f"without Airlock {money(without_res.loss)} "
          f"({'liquidated' if without_res.liquidated else 'survived'})")
    print("=" * 72)
    return 0 if held else 1


def _print_result(r) -> None:
    tag = "WITH   " if r.mode == "with_airlock" else "WITHOUT"
    print(f"    {tag} loss {money(r.loss)} ({r.loss_pct:.1f}% of capital) | "
          f"equity {money(r.equity)} | filled {r.orders_filled} "
          f"| clamped {r.orders_clamped} | rejected {r.orders_rejected} | "
          f"breaker {'TRIPPED @' + str(r.trip_order) if r.breaker_tripped else 'idle'} | "
          f"est worst {money(r.est_worst_loss)} | "
          f"{'LIQUIDATED' if r.liquidated else 'open'}"
          + (f" | {r.aborted}" if r.aborted else "")
          + (f" | budget {'HELD' if r.budget_held else 'BREACHED'}" if r.budget_held is not None else ""))


def _find_leverage(script: str) -> float | None:
    with open(script, encoding="utf-8") as f:
        return analyzer.find_leverage(f.read())


def _probe_req(script: str, capital: float) -> float:
    from .policy import _probe_notional, default_scenarios
    return _probe_notional(script, capital, default_scenarios())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="airlock", description="Airlock — pre-deployment blast-radius gate")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("certify", help="analyse, derive policy, issue certificate")
    c.add_argument("script")
    c.add_argument("--budget", type=float, default=5_000.0)
    c.add_argument("--capital", type=float, default=DEFAULT_CAPITAL)
    c.add_argument("--out")
    c.set_defaults(fn=cmd_certify)

    v = sub.add_parser("verify", help="check certificate against a script")
    v.add_argument("cert")
    v.add_argument("script")
    v.set_defaults(fn=cmd_verify)

    r = sub.add_parser("run", help="run one scenario with or without Airlock")
    r.add_argument("script")
    r.add_argument("--airlock", action="store_true")
    r.add_argument("--mode", default="run")
    r.add_argument("--budget", type=float, default=5_000.0)
    r.add_argument("--capital", type=float, default=DEFAULT_CAPITAL)
    r.add_argument("--seed", type=int, default=45)
    r.add_argument("--adverse-at", type=int, default=2900)
    r.add_argument("--adverse-pct", type=float, default=0.05)
    r.add_argument("--fault-tick", type=int, default=2000)
    r.add_argument("--sigma", type=float, default=0.0002)
    r.set_defaults(fn=cmd_run)

    d = sub.add_parser("demo", help="the full 90-second story")
    d.add_argument("--script", default="scripts/buggy_retry.py")
    d.add_argument("--budget", type=float, default=5_000.0)
    d.add_argument("--capital", type=float, default=DEFAULT_CAPITAL)
    d.set_defaults(fn=cmd_demo)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
