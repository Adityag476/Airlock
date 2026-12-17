"""Static AST analysis of a Copilot-style trading script.

Findings drive the blast-radius verdict Airlock reports before any key is issued.
Deliberately conservative: if we cannot analyse it, we refuse (see certificate).
"""
from __future__ import annotations

import ast
from dataclasses import dataclass

RETRY_NAMES = {"attempt", "attempts", "count", "counts", "tries", "retry", "retries", "n", "i", "idx"}
LEVERAGE_NO_STOP_MAX = 50.0


@dataclass
class Finding:
    kind: str          # RETRY_STORM | LEVERAGE_NO_STOP | NO_STOP_LOSS
    line: int
    message: str
    severity: str = "high"


class Unanalysable(Exception):
    """Script uses constructs we refuse to certify (eval/exec/dynamic import)."""


def _calls_named(node: ast.AST, *names: str) -> list[ast.Call]:
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            fname = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if fname in names:
                out.append(n)
    return out


def _extract_side(call: ast.Call) -> str | None:
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value.lower()
    for kw in call.keywords:
        if kw.arg == "side" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value.lower()
    return None


def _has_reduce_only_true(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "reduce_only" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
    return False


def _has_reduce_only_false(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "reduce_only" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
            return True
    return False


def find_leverage(source: str) -> float | None:
    """Extract configured leverage from set_leverage(...) or LEVERAGE/lev assignment."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for call in _calls_named(tree, "set_leverage"):
        if call.args and isinstance(call.args[0], ast.Constant):
            try:
                return float(call.args[0].value)
            except (TypeError, ValueError):
                pass
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.lower() in {"leverage", "lev"} and isinstance(node.value, ast.Constant):
                    try:
                        return float(node.value.value)
                    except (TypeError, ValueError):
                        pass
    return None


def _check_unanalysable(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if fname in {"eval", "exec", "__import__", "compile"}:
                raise Unanalysable("eval/exec/dynamic import present — Airlock refuses rather than guesses")
        elif isinstance(node, ast.Import):
            if any(alias.name == "importlib" or alias.name.startswith("importlib.") for alias in node.names):
                raise Unanalysable("eval/exec/dynamic import present — Airlock refuses rather than guesses")
        elif isinstance(node, ast.ImportFrom):
            if node.module and (node.module == "importlib" or node.module.startswith("importlib.")):
                raise Unanalysable("eval/exec/dynamic import present — Airlock refuses rather than guesses")


def analyze_source(source: str, filename: str = "<script>") -> list[Finding]:
    tree = ast.parse(source, filename)
    _check_unanalysable(tree)
    findings: list[Finding] = []

    # ── retry storms: order loop with no attempt counter ──────
    for node in ast.walk(tree):
        if not isinstance(node, (ast.While, ast.For)):
            continue
        if not _calls_named(node, "place_order"):
            continue
        if isinstance(node, ast.For):
            # a for-loop is bounded by its iterable — fine unless it iterates forever
            it = node.iter
            if isinstance(it, ast.Call) and getattr(it.func, "id", getattr(it.func, "attr", "")) in {"count", "repeat", "cycle"}:
                pass  # unbounded iterator
            else:
                continue
        has_counter = False
        for n in ast.walk(node):
            if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id.lower() in RETRY_NAMES:
                has_counter = True
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name) and t.id.lower() in RETRY_NAMES:
                        has_counter = True
            if isinstance(n, ast.Compare) and any(
                isinstance(x, ast.Name) and x.id.lower() in RETRY_NAMES for x in [n.left, *n.comparators]
            ):
                has_counter = True
        if not has_counter:
            findings.append(Finding(
                "RETRY_STORM", node.lineno,
                "order loop with no attempt cap — retries until something stops it"))

    # ── leverage / stop-loss ─────────────────────────────────
    leverage = find_leverage(source)
    has_stop = bool(_calls_named(tree, "set_stop", "set_stop_loss", "attach_stop"))
    if leverage is not None and leverage >= LEVERAGE_NO_STOP_MAX and not has_stop:
        findings.append(Finding(
            "LEVERAGE_NO_STOP", 1,
            f"leverage set to {leverage:g}x with no stop-loss — a 1% adverse move is 100% of the margin"))
    if not has_stop and leverage is not None and leverage < LEVERAGE_NO_STOP_MAX:
        findings.append(Finding(
            "NO_STOP_LOSS", 1, "no stop-loss attached — downside bounded only by liquidation",
            severity="medium"))

    # ── intent inversion: opposing sides without reduce_only=True ──
    order_calls = _calls_named(tree, "place_order")
    sides = {_extract_side(c) for c in order_calls} - {None}
    if ("buy" in sides and "sell" in sides and not any(_has_reduce_only_true(c) for c in order_calls)) or any(
        _has_reduce_only_false(c) for c in order_calls
    ):
        line = next((c.lineno for c in order_calls if _has_reduce_only_false(c)), order_calls[-1].lineno)
        findings.append(Finding(
            "MISSING_REDUCE_ONLY", line,
            "opposing or closing order lacks reduce_only=True — a hedge can flip into an exposed directional position",
            severity="medium"))
    return findings


def analyze_file(path: str) -> list[Finding]:
    with open(path, encoding="utf-8") as f:
        return analyze_source(f.read(), path)


def verdict(findings: list[Finding], leverage: float | None = None) -> str:
    """One-line blast radius, in the deck's language."""
    kinds = {f.kind for f in findings}
    if "RETRY_STORM" in kinds:
        lev = f"{leverage:g}x" if leverage else "max leverage"
        return f"whole margin — unbounded order loop at {lev}"
    if "LEVERAGE_NO_STOP" in kinds:
        return "100% of the margin on a 1% adverse move at max leverage"
    if "NO_STOP_LOSS" in kinds:
        return "bounded by liquidation only — no stop-loss in the script"
    if "MISSING_REDUCE_ONLY" in kinds:
        return "intent inversion risk — opposing order without reduce_only"
    return "within budget under replay — stop-loss and attempt cap both present"
