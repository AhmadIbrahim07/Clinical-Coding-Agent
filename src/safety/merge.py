"""
Document-level merge of duplicate safety alerts (KG-005, invariant I8).

Two alerts are duplicates when they have the same alert type and the same set of implicated drugs
(case-insensitive): the reviewer would see the same issue twice. They are merged into one alert that keeps
the HIGHEST severity, needs action if any part did, and carries the union of sources, rationales, messages,
conditions and evidence. Merging can therefore never lower severe-alert recall. Medications that pointed
at a merged-away alert point at the kept one.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from src.safety.interaction_sources import SEVERITY_RANK
from src.schemas.canonical import NormalizedMedication, SafetyAlert


def _key(a: SafetyAlert) -> Tuple[str, FrozenSet[str]]:
    return a.alert_type.value, frozenset(x.lower() for x in a.implicated_drugs)


def _join(values, sep: str) -> str:
    return sep.join(dict.fromkeys(v for v in values if v))


def merge_duplicate_alerts(alerts: Sequence[SafetyAlert],
                           medications: Optional[List[NormalizedMedication]] = None) -> List[SafetyAlert]:
    groups: Dict[Tuple[str, FrozenSet[str]], List[SafetyAlert]] = {}
    for a in alerts:
        groups.setdefault(_key(a), []).append(a)
    replaced: Dict[str, SafetyAlert] = {}
    out: List[SafetyAlert] = []
    for a in alerts:
        group = groups[_key(a)]
        if a is not group[0]:
            continue
        if len(group) == 1:
            out.append(a)
            continue
        base = max(group, key=lambda x: SEVERITY_RANK[x.severity])      # first of the most severe
        merged = base.model_copy(update={
            "message": _join([base.message] + [x.message for x in group if x is not base], " Also: "),
            "clinical_rationale": _join([x.clinical_rationale for x in group], "; "),
            "source_reference": _join([x.source_reference for x in group], " | "),
            "implicated_conditions": list(dict.fromkeys(c for x in group for c in x.implicated_conditions)),
            "action_required": any(x.action_required for x in group),
            "override_reason": next((x.override_reason for x in group if x.override_reason), None),
            "evidence": list({(e.start, e.end, e.text): e for x in group for e in x.evidence}.values()),
        })
        for x in group:
            replaced[x.id] = merged
        out.append(merged)
    if replaced and medications:
        for m in medications:
            new, seen = [], set()
            for a in m.alerts:
                a = replaced.get(a.id, a)
                if a.id not in seen:
                    seen.add(a.id)
                    new.append(a)
            m.alerts = new
    return out
