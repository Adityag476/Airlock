import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from airlock import analyzer

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")

def test_buggy_flags_retry_storm_and_leverage():
    findings = analyzer.analyze_file(os.path.join(ROOT, "buggy_retry.py"))
    kinds = {f.kind for f in findings}
    assert "RETRY_STORM" in kinds
    assert "LEVERAGE_NO_STOP" in kinds
    assert analyzer.verdict(findings, 100).startswith("whole margin")

def test_clean_has_no_findings():
    findings = analyzer.analyze_file(os.path.join(ROOT, "clean_grid.py"))
    assert findings == []
    assert analyzer.verdict(findings, 5).startswith("within budget")

def test_leverage_default_flagged_but_bounded():
    findings = analyzer.analyze_file(os.path.join(ROOT, "leverage_default.py"))
    kinds = {f.kind for f in findings}
    assert "LEVERAGE_NO_STOP" in kinds
    assert "RETRY_STORM" not in kinds     # bounded retries: no false storm flag

def test_refuses_eval():
    try:
        analyzer.analyze_source("exec('x')", "x.py")
        assert False, "should refuse"
    except analyzer.Unanalysable:
        pass
