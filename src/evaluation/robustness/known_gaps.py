"""
Known-gap registry (data/eval/robustness_known_gaps.json, docs/adr/0006-robustness-harness.md).

One entry per ROOT CAUSE, never per note:

    {"id": "KG-001", "invariant": "I9", "cluster": "assertion",
     "match": {"detail": "regex on the violation detail", "tags": ["p:..."], "areas": ["renal"]},
     "example": "rb-dev-cardiology-410100000", "since": "2026-12-09",
     "backlog": "RB-1", "summary": "...", "backend": "stub"}    # backend optional

An entry with "backend" only applies on that terminology backend: some gaps only surface on the
small stub catalogs CI uses (e.g. an unknown drug); they are replayed in CI, not on the store.

A violation matched by an entry is a KNOWN GAP: reported next to passes with equal weight and
xfail-ed in tests, never counted as a pass. An unmatched violation is a NEW FAILURE and fails CI.
Every entry must still reproduce on the fixed corpus, and must link to an open BACKLOG item; an entry
whose gap is fixed is deleted in the same PR as the fix.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[3]
REGISTRY = ROOT / "data" / "eval" / "robustness_known_gaps.json"


def load(path: Path = REGISTRY) -> List[Dict]:
    return json.loads(path.read_text(encoding="utf-8"))["entries"] if path.exists() else []


def registry_digest(path: Path = REGISTRY) -> str:
    import hashlib
    data = path.read_bytes().replace(b"\r\n", b"\n") if path.exists() else b""
    return hashlib.sha256(data).hexdigest()


def current_backend() -> str:
    """"store" (built FY2027 stores) or "stub" (CI, no stores)."""
    from src.config import settings
    built = (settings.BUILD_DIR / "manifest.json").exists()
    return "store" if built and settings.TERMINOLOGY_BACKEND != "stub" else "stub"


def matches(entry: Dict, violation, tags, area: str) -> bool:
    if entry["invariant"] != violation.id:
        return False
    if entry.get("backend") and entry["backend"] != current_backend():
        return False
    m = entry.get("match", {})
    if m.get("detail") and not re.search(m["detail"], violation.detail):
        return False
    if any(t not in tags for t in m.get("tags", [])):
        return False
    if m.get("areas") and area not in m["areas"]:
        return False
    return True


def classify(violations, tags, area: str, entries: Optional[List[Dict]] = None) -> List[Optional[str]]:
    """Registry entry id per violation, or None for a new failure."""
    entries = load() if entries is None else entries
    out = []
    for v in violations:
        hit = next((e["id"] for e in entries if matches(e, v, tags, area)), None)
        out.append(hit)
    return out
