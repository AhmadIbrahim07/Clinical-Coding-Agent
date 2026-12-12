"""
Document-level merge of duplicate safety alerts (KG-005, invariant I8), with the BRU-4 guard (fixes-4).

Alerts are grouped by alert type and the set of implicated drugs (case-insensitive). Inside a group:
- non-severe alerts (moderate / minor) are merged into one: the reviewer would see the same issue twice;
- a SEVERE alert (major / contraindicated) needs its own override reason (BRU-4). It is merged only with
  exact duplicates of the same source rule (same rule key), never with another rule. A non-severe alert
  of that same rule (the same interaction graded lower by another source) joins it; a non-severe alert
  of any other rule never does. Two different severe rules on the same drugs stay two alerts.
The rule key is the alert's rule_id (set by the checker from its rule) or, when a checker has none, its
type and title (titles name the rule and the drug). The merged alert keeps the highest severity, needs
action if any part did, and carries the union of sources, rationales, messages, conditions and evidence,
so merging can never lower severe-alert recall. Medications that pointed at a merged-away alert point
at the kept one.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from src.safety.interaction_sources import SEVERITY_RANK
from src.schemas.canonical import AlertSeverity, NormalizedMedication, SafetyAlert

SEVERE = (AlertSeverity.MAJOR, AlertSeverity.CONTRAINDICATED)


def alerts_needing_override(alerts: Sequence[SafetyAlert]) -> List[SafetyAlert]:
    """BRU-4: the alerts that need a per-alert override reason before a document is accepted, and that
    route a document to review: the severe ones. Moderate, minor and INFO alerts never do on their own."""
    return [a for a in alerts if a.severity in SEVERE]


def rule_key(a: SafetyAlert) -> str:
    return a.rule_id or f"{a.alert_type.value}:{' '.join(a.title.lower().split())}"


def alert_identity(a: SafetyAlert) -> Tuple[str, FrozenSet[str], Optional[str]]:
    """Two alerts with the same identity are duplicates (I8): same type and drug set, and for a severe
    alert also the same source rule."""
    return (a.alert_type.value, frozenset(x.lower() for x in a.implicated_drugs),
            rule_key(a) if a.severity in SEVERE else None)


def _join(values, sep: str) -> str:
    return sep.join(dict.fromkeys(v for v in values if v))


def merge_duplicate_alerts(alerts: Sequence[SafetyAlert],
                           medications: Optional[List[NormalizedMedication]] = None) -> List[SafetyAlert]:
    for a in alerts:
        if not a.rule_id:
            a.rule_id = rule_key(a)
    severe_keys = {alert_identity(a) for a in alerts if a.severity in SEVERE}

    def key(a: SafetyAlert) -> Tuple:
        k = alert_identity(a)
        same_rule = (k[0], k[1], rule_key(a))
        return same_rule if k[2] is None and same_rule in severe_keys else k

    groups: Dict[Tuple, List[SafetyAlert]] = {}
    for a in alerts:
        groups.setdefault(key(a), []).append(a)
    replaced: Dict[str, SafetyAlert] = {}
    out: List[SafetyAlert] = []
    for a in alerts:
        group = groups[key(a)]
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
            "rule_id": _join([x.rule_id for x in group], "|"),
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
