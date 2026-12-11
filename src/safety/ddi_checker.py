"""
Drug-Drug Interaction (DDI) Checker
Complies with FSD §3.7 (Module M7.4) and BRD §8.3 (BR-024, BRU-4).

Deterministic lookup across interaction sources (B3): the curated label-cited overlay plus
DDInter when its store is built. One alert per medication pair; its severity is the highest
reported by any source and every source reference is cited.
"""

import json
from pathlib import Path
from typing import List, Optional

from src.config import settings
from src.schemas.canonical import NormalizedMedication, SafetyAlert, AlertType
from src.safety.interaction_sources import (
    CompositeSource, CuratedRuleSource, DDInterSource, ReviewedSource, SEVERITY_RANK,
)

_PRIORITY = {"pharmacist_reviewed": 2, "curated_overlay": 1}


def _ddinter_source() -> Optional[DDInterSource]:
    if settings.TERMINOLOGY_BACKEND == "stub":
        return None
    mpath = settings.BUILD_DIR / "manifest.json"
    if not mpath.exists():
        return None
    entry = json.loads(mpath.read_text(encoding="utf-8")).get("ddinter")
    if not entry or not (settings.BUILD_DIR / entry["db"]).exists():
        return None
    return DDInterSource(settings.BUILD_DIR / entry["db"])


class DDIChecker:
    def __init__(self, rules_path: Optional[Path] = None, use_ddinter: bool = True, sources=None):
        self.rules_path = rules_path or (settings.SAFETY_DIR / "ddi_rules.json")
        self._fixed = sources
        self._curated = CuratedRuleSource(self.rules_path)
        self._ddinter = _ddinter_source() if (use_ddinter and sources is None) else None
        self._reviewed = ReviewedSource()
        self.rules = getattr(sources[0], "rules", []) if sources else self._curated.rules  # backward compatibility

    def _sources(self):
        """Phase I: curated overlay unless unsigned in reviewed mode; DDInter in development only;
        pharmacist-approved rules always."""
        if self._fixed is not None:
            return self._fixed
        from src.knowledge import runtime
        out = []
        if runtime.curated_allowed("ddi_rules.json"):
            out.append(self._curated)
        if self._ddinter is not None and runtime.ddinter_allowed():
            out.append(self._ddinter)
        out.append(self._reviewed)
        return out

    @property
    def source(self) -> CompositeSource:
        return CompositeSource(self._sources())

    def active_source_names(self):
        return [s.name for s in self._sources()]

    @property
    def versions(self):
        return self.source.versions

    def check_interactions(self, medications: List[NormalizedMedication]) -> List[SafetyAlert]:
        alerts: List[SafetyAlert] = []
        if len(medications) < 2:
            return alerts

        for findings in self.source.find(medications):
            # Highest severity wins; on ties prefer the curated (label-cited, richer) text.
            primary = max(findings, key=lambda f: (SEVERITY_RANK[f.severity], _PRIORITY.get(f.source_name, 0)))
            refs = list(dict.fromkeys(f.source_reference for f in findings))
            others = [f for f in findings if f is not primary]
            message = primary.message
            if others:
                message += " Also listed by: " + "; ".join(
                    f"{f.source_name} ({f.severity.value})" for f in others) + "."
            notes = [n for f in findings for n in f.notes]
            if notes:
                message += " Note: " + "; ".join(dict.fromkeys(notes)) + "."
            a, b = primary.med_a, primary.med_b
            alert = SafetyAlert(
                alert_type=AlertType.DDI,
                severity=primary.severity,
                title=f"DDI: {a.generic_name} + {b.generic_name} ({primary.title})",
                message=message,
                implicated_drugs=[a.generic_name, b.generic_name],
                clinical_rationale=primary.clinical_rationale,
                source_reference=" | ".join(refs),
                action_required=any(f.action_required for f in findings),
                # One interaction, several citations: every source rule is recorded (fixes-4 decision).
                rule_id="|".join(dict.fromkeys(f.rule_id for f in findings if f.rule_id)) or None,
            )
            alerts.append(alert)
            for med in {a.id: a, b.id: b}.values():
                med.alerts.append(alert)
        return alerts
