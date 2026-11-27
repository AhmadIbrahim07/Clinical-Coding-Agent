"""
Approved knowledge as the safety checks see it (Phase I5).

A snapshot of approved, not superseded rules, completed drugs and file sign-offs, rebuilt after
any change in this process and at most SNAPSHOT_TTL seconds old for changes made by another
process. Pending and rejected candidates are never visible here.

Modes (settings.KNOWLEDGE_BASE_CLASS):
- development:          approved rules apply on top of the development knowledge (DDInter included);
- pharmacist_reviewed:  only approved rules and signed-off curated files apply; DDInter is off;
                        every drug without completed review and every unsigned file is flagged;
- licensed:             a licensed knowledge base; DDInter is off (non-commercial licence).
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select

from src.config import settings

SNAPSHOT_TTL = 30.0
_lock = threading.Lock()
_snap: Optional["Snapshot"] = None
_built = 0.0


def reviewed_mode() -> bool:
    return settings.KNOWLEDGE_BASE_CLASS == "pharmacist_reviewed"


def ddinter_allowed() -> bool:
    """Client decision 2026-11-26: DDInter (CC BY-NC-SA) is for development only."""
    return settings.KNOWLEDGE_BASE_CLASS == "development"


def citation(rule: Dict[str, Any]) -> str:
    ev = (rule.get("evidence") or [{}])[0]
    rv = rule.get("reviewer") or {}
    date = (rule.get("decided_at") or "")[:10]
    src = f"{ev.get('source', 'source not recorded')} {ev.get('version') or ''}".strip()
    if ev.get("url"):
        src += f" ({ev['url']})"
    return f"{src}; reviewed by {rv.get('full_name', rule.get('decided_by'))}, RPh ({rv.get('license_state', '?')}) on {date}"


class Snapshot:
    def __init__(self, rules: List[Dict[str, Any]], covered: Dict[str, str], signoffs: Dict[str, set], reviewers: int):
        self.rules = rules
        self.covered_rxcuis = covered
        self.signoffs = signoffs
        self.active_reviewers = reviewers
        # What changes a result: approved rules (id + value), completed drugs, signed file versions.
        import hashlib
        basis = json.dumps({"rules": sorted((r["id"], json.dumps(r["final"], sort_keys=True)) for r in rules),
                            "covered": sorted(covered), "files": {k: sorted(v) for k, v in sorted(signoffs.items())}},
                           sort_keys=True)
        self.revision = hashlib.sha256(basis.encode()).hexdigest()[:16]
        self.by_drug: Dict[str, List[Dict[str, Any]]] = {}
        self.ddi_pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for r in rules:
            if r["kind"] == "ddi":
                pair = tuple(sorted((r["drug_rxcui"], r["other_rxcui"])))
                self.ddi_pairs[pair] = r
            else:
                self.by_drug.setdefault(r["drug_rxcui"], []).append(r)

    # ---------------------------------------------------------------- lookups
    @staticmethod
    def resolve(name_or_rxcui: str) -> List[str]:
        """Ingredient RXCUIs for a generic name (or an RXCUI given directly)."""
        if name_or_rxcui.isdigit():
            return [name_or_rxcui]
        from src.terminology.loader import get_rxnorm_catalog
        cat = get_rxnorm_catalog()
        rec = cat.lookup_exact(name_or_rxcui)
        if not rec:
            from src.nlp.text_utils import normalize_drug_key
            rec = cat.lookup_exact(normalize_drug_key(name_or_rxcui))
        if not rec:
            return []
        return list(rec.get("ingredient_rxcuis") or ([rec["rxnorm_cui"]] if rec.get("rxnorm_cui") else []))

    def covered(self, rxcuis: Iterable[str]) -> bool:
        ids = [r for r in rxcuis if r]
        return bool(ids) and all(r in self.covered_rxcuis for r in ids)

    def _single(self, name_or_rxcui: str) -> Optional[str]:
        ids = self.resolve(name_or_rxcui)
        return ids[0] if len(ids) == 1 else None

    def rules_for(self, name_or_rxcui: str, kind: str) -> List[Dict[str, Any]]:
        rx = self._single(name_or_rxcui)
        return [r for r in self.by_drug.get(rx, []) if r["kind"] == kind] if rx else []

    def has_any(self, name_or_rxcui: str) -> bool:
        rx = self._single(name_or_rxcui)
        return bool(rx and (self.by_drug.get(rx) or rx in self.covered_rxcuis))

    def max_dose(self, name_or_rxcui: str, route: Optional[str] = None) -> Optional[Dict[str, Any]]:
        rules = self.rules_for(name_or_rxcui, "max_daily_dose")
        if not rules:
            return None
        if len(rules) > 1:
            pick = [r for r in rules if r["final"].get("route") == (route or "oral")]
            if len(pick) != 1:
                return None                         # several routes and none matches: no silent choice
            rules = pick
        r = rules[0]
        return {**r["final"], "source_reference": citation(r)}

    def renal(self, name_or_rxcui: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for r in self.rules_for(name_or_rxcui, "renal"):
            f = r["final"]
            if f["measure"] == "egfr" or f["apply_to_egfr"]:
                action = r["context"].get("action") or r["subject"].split(":", 1)[-1]
                out[action] = {**f, "source_reference": citation(r)}
        return out

    def indications(self, name_or_rxcui: str) -> List[str]:
        return [t for r in self.rules_for(name_or_rxcui, "indication") for t in r["final"]["terms"]]

    def contraindication_rules(self) -> List[Dict[str, Any]]:
        out = []
        for rx, rules in self.by_drug.items():
            for r in rules:
                if r["kind"] != "contraindication":
                    continue
                f = r["final"]
                out.append({"drug": r["drug_name"].title(), "contraindicated_conditions": f["condition_terms"],
                            "condition_codes": f["icd10cm_prefixes"], "severity": f["severity"],
                            "title": f"{f['condition']} (pharmacist-reviewed)", "message": f["message"],
                            "clinical_rationale": f"Approved contraindication: {f['condition']}.",
                            "source_reference": citation(r)})
        return out

    def ddi(self, a: str, b: str) -> Optional[Dict[str, Any]]:
        return self.ddi_pairs.get(tuple(sorted((a, b))))

    def population(self, kind: str) -> Dict[str, Dict[str, Any]]:
        """{drug name: {"severity", "text", "source_reference"}} for pregnancy / lactation; 'none' omitted."""
        out = {}
        for rules in self.by_drug.values():
            for r in rules:
                if r["kind"] == kind and r["final"]["severity"] != "none":
                    out[r["drug_name"]] = {"severity": r["final"]["severity"], "text": r["final"]["text"],
                                           "source_reference": citation(r)}
        return out

    def file_signed(self, name: str) -> bool:
        from src.knowledge.store import file_sha256
        return file_sha256(name) in self.signoffs.get(name, set())


def _build() -> Snapshot:
    from src.storage.db import KbCandidate, KbDrugCoverage, KbFileSignoff, KbReviewer, session
    with session() as s:
        rules = []
        for c in s.scalars(select(KbCandidate).where(KbCandidate.status == "approved")):
            rules.append({"id": c.id, "kind": c.kind, "drug_rxcui": c.drug_rxcui, "drug_name": c.drug_name,
                          "other_rxcui": c.other_rxcui, "subject": c.subject,
                          "context": json.loads(c.context_json or "{}"), "final": json.loads(c.final_json),
                          "evidence": json.loads(c.evidence_json or "[]"), "decided_by": c.decided_by,
                          "reviewer": json.loads(c.reviewer_json) if c.reviewer_json else None,
                          "decided_at": c.decided_at.isoformat() if c.decided_at else None})
        covered = {r.rxcui: r.name for r in s.scalars(select(KbDrugCoverage))}
        signoffs: Dict[str, set] = {}
        for f in s.scalars(select(KbFileSignoff)):
            signoffs.setdefault(f.file, set()).add(f.sha256)
        reviewers = len(list(s.scalars(select(KbReviewer.username).where(KbReviewer.active.is_(True)))))
    return Snapshot(rules, covered, signoffs, reviewers)


def current() -> Snapshot:
    global _snap, _built
    with _lock:
        if _snap is None or time.monotonic() - _built > SNAPSHOT_TTL:
            _snap, _built = _build(), time.monotonic()
        return _snap


def invalidate() -> None:
    global _snap
    with _lock:
        _snap = None


def curated_allowed(name: str) -> bool:
    """A curated JSON file is used unless reviewed mode is on and its current content is not signed off."""
    return not reviewed_mode() or current().file_signed(name)


def document_flags(medications) -> List[str]:
    """Review flags for pharmacist_reviewed mode: unsigned curated files and drugs without completed review."""
    if not reviewed_mode():
        return []
    from src.knowledge.store import CURATED_FILES
    snap = current()
    flags = [f"knowledge_file_not_reviewed:{f}" for f in CURATED_FILES if not snap.file_signed(f)]
    for m in medications:
        if not m.rxnorm_cui:
            continue                                # unresolved drugs already go to hold_verify_prescriber
        ids = m.ingredient_rxcuis or [m.rxnorm_cui]
        if not snap.covered(ids):
            flags.append(f"no_reviewed_drug_knowledge:{m.generic_name}")
    return flags


PHARMACIST_ONLY_FLAGS = ("no_reviewed_drug_knowledge", "knowledge_file_not_reviewed")


def check_ready_for_production() -> None:
    if not reviewed_mode():
        return
    invalidate()
    snap = current()
    if snap.active_reviewers < 1:
        raise RuntimeError("pharmacist_reviewed knowledge base: no active registered pharmacist reviewer")
    if not snap.covered_rxcuis:
        raise RuntimeError("pharmacist_reviewed knowledge base: no drug has a completed (covered) review")
