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

One alert per clinical issue (Phase 2, user decision D5; ADR 0007). finalize_alerts() then joins the severe and
non-severe alerts of ONE named issue (hyperkalaemia, bleeding, pregnancy, liver, renal:<drug> ...) into one alert with one
override. This replaces the RB-20 guard inside a named issue only. `covers` lists every joined finding with its rule,
severity and source; an alert without a named issue is never joined to anything.
"""
from __future__ import annotations

import re
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

from src.nlp.text_utils import normalize_drug_key
from src.safety.interaction_sources import SEVERITY_RANK
from src.safety.lab_checks import bleeding_group, potassium_group
from src.schemas.canonical import AlertSeverity, AlertType, CoveredAlert, NormalizedMedication, SafetyAlert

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
    _repoint(medications, replaced)
    return out


def _repoint(medications: Optional[List[NormalizedMedication]], replaced: Dict[str, SafetyAlert]) -> None:
    if not replaced:
        return
    for m in medications or []:
        new, seen = [], set()
        for a in m.alerts:
            a = replaced.get(a.id, a)
            if a.id not in seen:
                seen.add(a.id)
                new.append(a)
        m.alerts = new


# ------------------------------------------------------------------ one alert per clinical issue (D5)
HYPERK = "hyperkalaemia"
_ISSUE_TITLE = {HYPERK: "Hyperkalaemia Risk", "bleeding": "Bleeding Risk", "pregnancy": "Pregnancy Risk",
                "liver": "Liver Risk", "hyponatraemia": "Low Sodium Risk"}
_RENAL_CONDITION = re.compile(r"(?i)^(?:N18|egfr\b)|\bckd\b|renal impairment")


def _renal_issue(drug: str) -> str:
    """The renal problem of a potassium-sparing drug is hyperkalaemia, so it belongs to that issue."""
    return HYPERK if potassium_group(drug) == "sparing" else f"renal:{normalize_drug_key(drug)}"


def issue_of(a: SafetyAlert) -> Optional[str]:
    """The named clinical issue of an alert, or None (never joined). Deterministic, from its type, drugs and condition."""
    if a.issue:
        return a.issue
    drugs = a.implicated_drugs
    if a.alert_type == AlertType.RENAL_DOSE and drugs:
        return _renal_issue(a.rule_id[6:] if (a.rule_id or "").startswith("RENAL:") else drugs[0])
    if a.alert_type == AlertType.DRUG_DISEASE and drugs and a.implicated_conditions:
        condition = a.implicated_conditions[0]
        if _RENAL_CONDITION.search(condition):
            return _renal_issue(drugs[0])
        if condition.lower() == "pregnancy" or condition == "O00-O9A":
            return "pregnancy"
        if "hyperkal" in condition.lower():
            return HYPERK
    if a.alert_type == AlertType.HEPATIC_DOSE:
        return "liver"
    if a.alert_type == AlertType.DDI and len(drugs) == 2:
        if all(potassium_group(d) for d in drugs):
            return HYPERK
        groups = [bleeding_group(d) for d in drugs]
        if all(groups) and groups != ["nsaid", "nsaid"]:
            return "bleeding"
    return None


def _cover(a: SafetyAlert, kind: str) -> CoveredAlert:
    return CoveredAlert(kind=kind, rule_id=a.rule_id, alert_type=a.alert_type, severity=a.severity, title=a.title,
                        message=a.message, drugs=list(a.implicated_drugs), source_reference=a.source_reference,
                        action_required=a.action_required)


def consolidate_issues(alerts: Sequence[SafetyAlert],
                       medications: Optional[List[NormalizedMedication]] = None) -> List[SafetyAlert]:
    groups: Dict[str, List[SafetyAlert]] = {}
    for a in alerts:
        a.issue = issue_of(a)
        groups.setdefault(a.issue or a.id, []).append(a)
    replaced: Dict[str, SafetyAlert] = {}
    out: List[SafetyAlert] = []
    for key, group in groups.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        group = sorted(group, key=lambda x: -SEVERITY_RANK[x.severity])
        base = group[0]
        lead = next((x for x in group if x.alert_type == AlertType.LAB_DRUG), base)     # its text names the lab value
        ordered = [lead] + [x for x in group if x is not lead]
        names: Dict[str, str] = {}
        for x in ordered:
            for d in x.implicated_drugs:
                names.setdefault(d.lower(), d)
        drugs = list(names.values())
        labs = list({(e.start, e.end): e for x in ordered for e in x.lab_evidence}.values())
        title = base.title
        if key in _ISSUE_TITLE:
            quoted = ", ".join(e.text.strip() for e in labs)
            title = _ISSUE_TITLE[key] + (f" ({quoted})" if quoted else "") + ": " + ", ".join(drugs)
        merged = lead.model_copy(update={
            "severity": base.severity, "title": title, "implicated_drugs": drugs, "rule_id": f"ISSUE:{key}", "issue": key,
            "message": f"{lead.message} This alert covers {len(group)} findings on the same issue; each is listed with its source.",
            "clinical_rationale": _join([x.clinical_rationale for x in ordered], "; "),
            "source_reference": _join([x.source_reference for x in ordered], " | "),
            "implicated_conditions": list(dict.fromkeys(c for x in ordered for c in x.implicated_conditions)),
            "action_required": any(x.action_required for x in group),
            "evidence": list({(e.start, e.end, e.text): e for x in ordered for e in x.evidence}.values()),
            "lab_evidence": labs, "covers": [_cover(x, "issue") for x in group],
        })
        replaced.update({x.id: merged for x in group})
        out.append(merged)
    _repoint(medications, replaced)
    return out


def fold_high_alert_flags(alerts: Sequence[SafetyAlert],
                          medications: Optional[List[NormalizedMedication]] = None) -> List[SafetyAlert]:
    """D4: a drug's ISMP high-alert flag is shown inside the drug's first action-required alert; without one it stays an
    alert of its own. A flag that also says 'controlled substance' is never folded."""
    out, replaced = list(alerts), {}
    for a in alerts:
        if a.alert_type != AlertType.HIGH_ALERT or not a.title.startswith("ISMP high-alert"):
            continue
        drugs = {d.lower() for d in a.implicated_drugs}
        host = next((x for x in out if x is not a and x.action_required and x.alert_type != AlertType.HIGH_ALERT
                     and drugs <= {d.lower() for d in x.implicated_drugs}), None)
        if host is not None:
            host.covers.append(_cover(a, "high_alert"))
            host.message += f" {a.title}."
            replaced[a.id] = host
            out.remove(a)
    _repoint(medications, replaced)
    return out


def finalize_alerts(alerts: Sequence[SafetyAlert],
                    medications: Optional[List[NormalizedMedication]] = None) -> List[SafetyAlert]:
    """Duplicates merged, one alert per issue, high-alert flags folded, most severe first. A severe hyperkalaemia alert that
    rests on a potassium value comes before everything else (Phase 2 requirement)."""
    out = consolidate_issues(merge_duplicate_alerts(alerts, medications), medications)
    out.sort(key=lambda a: (not (a.issue == HYPERK and a.severity in SEVERE and a.lab_evidence), -SEVERITY_RANK[a.severity]))
    return fold_high_alert_flags(out, medications)
