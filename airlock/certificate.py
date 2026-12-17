"""The Airlock certificate: policy + assumptions, bound to the script's SHA-256."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone

CERT_VERSION = 1


@dataclass
class Certificate:
    script_sha256: str
    script_name: str
    budget: float
    capital: float
    policy: dict                 # derived caps from the adversary
    findings: list[dict]
    verdict: str
    assumptions: list[str]
    untested_failure_classes: list[str]
    derived_at: str
    version: int = CERT_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.to_json())

    @staticmethod
    def load(path: str) -> "Certificate":
        with open(path, encoding="utf-8") as f:
            return Certificate(**json.load(f))


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(cert: Certificate, script_path: str) -> tuple[bool, str]:
    current = sha256_file(script_path)
    if current != cert.script_sha256:
        return False, "certificate VOID — script hash changed since certification"
    return True, "certificate valid — script hash matches"


def issue(script_path: str, budget: float, capital: float, policy: dict,
          findings: list, verdict_text: str) -> Certificate:
    return Certificate(
        script_sha256=sha256_file(script_path),
        script_name=os.path.basename(script_path),
        budget=budget, capital=capital, policy=policy,
        findings=[{"kind": f.kind, "line": f.line, "message": f.message} for f in findings],
        verdict=verdict_text,
        assumptions=[
            "simulator spreads/latency/rejects inflated (3x base spread)",
            "fault window bounded by rate limit and event safety cap",
            "worst-case loss estimated over conservative replay scenarios",
        ],
        untested_failure_classes=[
            "eval/exec/dynamic imports (refused, not analysed)",
            "venue behaviour beyond replayed scenarios",
            "cross-margin portfolio interactions",
        ],
        derived_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
