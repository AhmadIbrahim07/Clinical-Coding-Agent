"""
Lab-aware safety rules (Phase 2, docs/adr/0007-lab-aware-safety.md). Deterministic; every threshold, drug and citation is
data (data/knowledge/lab_rules.json), marked pending pharmacist review. The file is ignored in pharmacist_reviewed mode
until it is signed off, like every other curated file.

A lab value never creates a diagnosis or a code.
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from src.config import settings
from src.nlp.labs import PREGNANCY_TEST, select_values
from src.nlp.text_utils import _INGREDIENT_SPLIT, drug_matches, has_any_term
from src.schemas.canonical import AlertSeverity, AlertType, LabValue, NormalizedMedication, SafetyAlert

RULES_FILE = "lab_rules.json"
# Read by code that existed before the lab rules: renal checks, CKD-EPI and the FHIR observations.
BASE_ANALYTES = frozenset(("egfr", "crcl", "creatinine", "hba1c"))


@lru_cache(maxsize=1)
def _load() -> Dict[str, Any]:
    p = settings.KNOWLEDGE_DIR / RULES_FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def rules() -> Dict[str, Any]:
    from src.knowledge import runtime
    return _load() if runtime.curated_allowed(RULES_FILE) else {}


def analytes_read() -> FrozenSet[str]:
    """Analytes a rule reads. A value of any other analyte keeps its line flagged (I14)."""
    r = rules()
    if not r:
        return BASE_ANALYTES
    return BASE_ANALYTES | {r["hyperkalaemia"]["analyte"], r["hyponatraemia"]["analyte"], "inr", "alt", "ast", PREGNANCY_TEST} | \
        {q["analyte"] for q in r["queries"]}


# ------------------------------------------------------------------ helpers shared by the rules
def is_drug(generic_name: Optional[str], rule_drug: str) -> bool:
    """drug_matches, except that a potassium salt is compared whole: with the salt word stripped, "potassium chloride"
    would be "chloride" and match sodium chloride."""
    if rule_drug.startswith("potassium "):
        return any(" ".join(p.lower().split()) == rule_drug for p in _INGREDIENT_SPLIT.split(generic_name or ""))
    return drug_matches(generic_name, rule_drug)


def is_below(value: float, comparator: Optional[str], limit: float, inclusive: bool = False) -> bool:
    """Certainly below the limit. "<30" is below 30; ">60" is not below 60; "<60" is not certainly below 30."""
    if comparator == "<" and value <= limit:
        return True
    return comparator != "<" and (value < limit or (inclusive and value == limit and comparator is None))


def is_above(value: float, comparator: Optional[str], limit: float, inclusive: bool = False) -> bool:
    if comparator == ">" and value >= limit:
        return True
    return comparator != "<" and (value > limit or (inclusive and value == limit))


def cite(s: Dict[str, Any]) -> str:
    out = s["document"]
    if s.get("set_id"):
        out += f" (DailyMed set id {s['set_id']}" + (f", {s['label_date']}" if s.get("label_date") else "") + ")"
    out += f", {s['section']}" if s.get("section") else ""
    return out + (f" [{s['access']}]" if s.get("access") else "")      # "source not read directly" (RB-64)


def citations(sources: Sequence[Dict[str, Any]]) -> str:
    return " | ".join(dict.fromkeys(cite(s) for s in sources)) + " [pending pharmacist review]"


def shown(x: LabValue) -> str:
    """The value as the reader wrote it in canonical units, with everything that makes it less certain."""
    notes = []
    if x.unit_source == "inferred":
        notes.append(f"unit inferred: {x.unit_read_as}")
    if "conflicting_values" in x.flags:
        notes.append("several different values documented; the more dangerous one is used")
    if {"previous", "trend_first"} & set(x.flags):
        notes.append("written as an earlier value")
    return f"{x.display} {x.comparator or ''}{x.value:g}{' ' + x.unit if x.unit else ''}" + \
           (f" ({'; '.join(notes)})" if notes else "")


def potassium_group(generic_name: Optional[str]) -> Optional[str]:
    """supplement | sparing | ace_inhibitor | arb | trimethoprim | None."""
    return next((d["group"] for d in rules().get("hyperkalaemia", {}).get("drugs", []) if is_drug(generic_name, d["name"])), None)


def bleeding_group(generic_name: Optional[str]) -> Optional[str]:
    """anticoagulant | antiplatelet | nsaid | None."""
    groups = rules().get("bleeding_groups", {})
    return next((g for g in ("anticoagulant", "antiplatelet", "nsaid")
                 if any(is_drug(generic_name, d) for d in groups.get(g, []))), None)


PHASE = {"initial": "Applies to the starting dose.", "maintenance": "Applies to the maintenance dose.",
         "any": "Applies to starting and continuing the drug."}
_SEVERITY_ORDER = {"contraindicated": 0, "major": 1, "moderate": 2}


def has_renal_rules(generic_name: str) -> bool:
    return any(is_drug(generic_name, d) for d in rules().get("renal", {}))


def renal_finding(generic_name: str, vitals: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The most severe renal rule the patient meets for this drug, or None. The label's own measure is used. When only
    the other one is known it stands in, and the alert says so. A severe rule given in CrCl also fires on eGFR alone:
    the lower of the two decides, so that a calculated CrCl never hides a severe alert."""
    known = {k: (vitals[k], vitals.get(f"{k}_comparator")) for k in ("egfr", "crcl") if vitals.get(k) is not None}
    best = None
    for drug, bands in rules().get("renal", {}).items():
        if not known or not is_drug(generic_name, drug):
            continue
        for b in bands:
            order = [b["measure"]] if b["measure"] in known else list(known)
            if b["measure"] == "crcl" and b["severity"] != "moderate":
                order = [m for m in ("crcl", "egfr") if m in known]
            used = next((m for m in order if is_below(*known[m], b["limit"], b["inclusive"])), None)
            if used and (best is None or _SEVERITY_ORDER[b["severity"]] < _SEVERITY_ORDER[best["severity"]]):
                best = {**b, "drug": drug, "used": used, "value": known[used][0], "comparator": known[used][1] or ""}
    return best


class LabChecks:
    def run(self, meds: List[NormalizedMedication], diagnoses: Sequence[Any], vitals: Dict[str, Any],
            labs: Sequence[LabValue]) -> Tuple[List[SafetyAlert], List[str], List[str]]:
        """(alerts, clinician queries, review flags)."""
        r, now = rules(), select_values(labs)
        alerts: List[SafetyAlert] = []
        if r:
            self._potassium(r, meds, vitals, now, alerts)
            self._inr(r, meds, now, alerts)
            self._sodium(r, meds, now, alerts)
            self._liver(r, meds, now, alerts)
        flags = [f"lab_conflicting_values:{n}" for n, x in sorted(now.items()) if "conflicting_values" in x.flags]
        return alerts, self._queries(r, diagnoses, vitals, now) if r else [], flags

    # ------------------------------------------------------------------ clinician queries
    @staticmethod
    def _queries(r, diagnoses, vitals, now) -> List[str]:
        """One neutral question per abnormal value that no documented condition explains. It names no condition and
        creates no diagnosis: only the clinician can document one."""
        documented = [d.concept_text or d.documented_text for d in diagnoses
                      if d.assertion.value in ("present", "possible", "historical")
                      and d.status.value != "suggested_not_documented"]
        said = lambda terms: any(has_any_term(t, terms) for t in documented)
        age, sex = vitals.get("age_years"), (vitals.get("gender") or "").lower()
        who = "child" if age is not None and age < 15 else "pregnant" if vitals.get("pregnancy_status") == "pregnant" \
            else "male" if sex.startswith("m") else "female" if sex.startswith("f") else "unknown"
        out: List[str] = []
        for q in r["queries"]:
            x = now.get(q["analyte"])
            if x is None or {"previous", "trend_first"} & set(x.flags) or q.get("sex", who) != who \
                    or x.context not in q.get("context", [x.context]):
                continue
            limit = q["limit"] * (x.ref_high or r["liver"]["default_uln"][x.analyte]) if q["when"] == "above_uln" else q["limit"]
            hit = is_below(x.value, x.comparator, limit) if q["when"] == "below" \
                else is_above(x.value, x.comparator, limit, q["when"] == "at_least")
            if hit and not said(q["already_documented"]):
                side = "below" if q["when"] == "below" else "at or above" if q["when"] == "at_least" else "above"
                unit = f" {x.unit}" if x.unit else ""
                out.append(f"The documentation reports \"{x.evidence.text.strip()}\" ({side} {limit:g}{unit}). Based on your "
                           "clinical judgment, please document the clinical significance of this result, or state that it is "
                           "not clinically significant or cannot be determined.")
        t = now.get(PREGNANCY_TEST)
        if t is not None and t.value and vitals.get("pregnancy_status") is None \
                and not said(r["pregnancy_test_query"]["already_documented"]):
            out.append(f"The documentation reports \"{t.evidence.text.strip()}\". Please document the patient's current status, "
                       "or state that the result is not clinically significant or cannot be determined.")
        return out

    @staticmethod
    def _add(alerts: List[SafetyAlert], meds: List[NormalizedMedication], labs, *, severity: str, title: str,
             message: str, rationale: str, sources: Sequence[Dict[str, Any]], issue: Optional[str], rule_id: str,
             alert_type: AlertType = AlertType.LAB_DRUG, action_required: bool = True) -> None:
        a = SafetyAlert(alert_type=alert_type, severity=AlertSeverity(severity), title=title, message=message,
                        implicated_drugs=list(dict.fromkeys(m.generic_name for m in meds)), clinical_rationale=rationale,
                        source_reference=citations(sources), action_required=action_required, issue=issue, rule_id=rule_id,
                        lab_evidence=[x.evidence for x in (labs if isinstance(labs, list) else [labs])])
        alerts.append(a)
        for m in meds:
            m.alerts.append(a)

    # ------------------------------------------------------------------ potassium (D2)
    def _potassium(self, r, meds, vitals, now, alerts) -> None:
        cfg, x = r["hyperkalaemia"], now.get("potassium")
        if x is None or not is_above(x.value, x.comparator, cfg["above"]):
            return
        hits = [(m, d) for m in meds for d in cfg["drugs"] if is_drug(m.generic_name, d["name"])]
        if not hits:
            return
        egfr = vitals.get("egfr")
        low_egfr = egfr is not None and is_below(egfr, vitals.get("egfr_comparator"), cfg["egfr_severe_at_or_below"], True)
        contra = [d for _, d in hits if "contraindicated" in d and is_above(
            x.value, x.comparator, d["contraindicated"]["limit"], not d["contraindicated"]["above_only"])]
        severe = is_above(x.value, x.comparator, cfg["severe_at"], True) or low_egfr or \
            len({d["name"] for _, d in hits}) > 1 or any(d["group"] in ("supplement", "sparing") for _, d in hits)
        involved = list({m.id: m for m, _ in hits}.values())
        names = ", ".join(dict.fromkeys(m.generic_name for m in involved))
        self._add(alerts, involved, x, severity="contraindicated" if contra else ("major" if severe else "moderate"),
                  title=f"High Potassium with Potassium-Raising Drugs: {shown(x)} - {names}",
                  message=f"{shown(x)} with {names}, which can raise potassium further."
                          + (f" eGFR {egfr:g} also reduces potassium excretion." if low_egfr else "")
                          + (f" The label advises against {', '.join(d['name'] for d in contra)} at this level." if contra else "")
                          + " Review these drugs, repeat the potassium and assess for ECG changes.",
                  rationale="Potassium-raising drugs with a potassium above the normal range.",
                  sources=[cfg["source"]] + [d["source"] for _, d in hits], issue="hyperkalaemia", rule_id="LAB-K")

    # ------------------------------------------------------------------ INR (D3)
    def _inr(self, r, meds, now, alerts) -> None:
        cfg, x = r["inr"], now.get("inr")
        if x is None:
            return
        group = {m.id: bleeding_group(m.generic_name) for m in meds}
        warfarin = [m for m in meds if is_drug(m.generic_name, "warfarin")]
        if warfarin:
            if is_above(x.value, x.comparator, cfg["warfarin_above"]):
                involved = warfarin + [m for m in meds if group[m.id] and m not in warfarin]
                others = ", ".join(dict.fromkeys(m.generic_name for m in involved[len(warfarin):]))
                self._add(alerts, involved, x, severity="major", title=f"High INR on Warfarin: {shown(x)}",
                          message=f"{shown(x)} on warfarin. Above {cfg['warfarin_above']:g} the bleeding risk is higher with no "
                                  "added benefit in most patients."
                                  + (f" {others} adds to the bleeding risk." if others else "")
                                  + " Assess for bleeding and review the warfarin dose.",
                          rationale="INR above the range that adds benefit on warfarin.",
                          sources=[cfg["source"]] + ([r["bleeding_groups"]["source"]] if others else []),
                          issue="bleeding", rule_id="LAB-INR-WARFARIN")
            return
        doacs = [(m, d) for m in meds for d in cfg["doacs"] if is_drug(m.generic_name, d["name"])]
        if doacs:
            if is_above(x.value, x.comparator, cfg["doac_note_at"], True):
                names = ", ".join(dict.fromkeys(m.generic_name for m, _ in doacs))
                self._add(alerts, [m for m, _ in doacs], x, severity="moderate", action_required=False,
                          title=f"INR Not Reliable for {names}: {shown(x)}",
                          message=f"INR does not measure the effect of {names}. Do not use {shown(x)} to judge its "
                                  "anticoagulant effect; assess bleeding clinically.",
                          rationale="INR is affected by, but does not measure, direct oral anticoagulants.",
                          sources=[d["source"] for _, d in doacs], issue="inr_interpretation", rule_id="LAB-INR-DOAC")
            return
        nsaids = [m for m in meds if group[m.id] == "nsaid"]
        if nsaids and is_above(x.value, x.comparator, cfg["nsaid_at"], True):
            names = ", ".join(dict.fromkeys(m.generic_name for m in nsaids))
            self._add(alerts, nsaids, x, severity="moderate", title=f"Raised INR with an NSAID: {shown(x)} - {names}",
                      message=f"{shown(x)} with {names} and no warfarin on this note. NSAIDs add to the bleeding risk; "
                              "clarify the cause of the raised INR and review the NSAID.",
                      rationale="Raised INR with a drug that increases bleeding risk.",
                      sources=[cfg["nsaid_source"]], issue="bleeding", rule_id="LAB-INR-NSAID")

    # ------------------------------------------------------------------ sodium
    def _sodium(self, r, meds, now, alerts) -> None:
        cfg, x = r["hyponatraemia"], now.get("sodium")
        if x is None or not is_below(x.value, x.comparator, cfg["moderate_below"]):
            return
        hits = [(m, d) for m in meds for d in cfg["drugs"] if is_drug(m.generic_name, d["name"])]
        if not hits:
            return
        involved = list({m.id: m for m, _ in hits}.values())
        names = ", ".join(dict.fromkeys(m.generic_name for m in involved))
        self._add(alerts, involved, x, severity="major" if is_below(x.value, x.comparator, cfg["severe_below"]) else "moderate",
                  title=f"Low Sodium with {names}: {shown(x)}",
                  message=f"{shown(x)} with {names}, which can cause or worsen low sodium. Review these drugs, repeat the "
                          "sodium and assess for symptoms.",
                  rationale="Drug that can lower sodium with a sodium below 130 mmol/L.",
                  sources=[cfg["source"]] + [d["source"] for _, d in hits], issue="hyponatraemia", rule_id="LAB-NA")

    # ------------------------------------------------------------------ ALT / AST
    def _liver(self, r, meds, now, alerts) -> None:
        cfg = r["liver"]
        for m in {m.generic_name: m for m in meds}.values():
            d = next((d for d in cfg["drugs"] if is_drug(m.generic_name, d["name"])), None)
            if d is None:
                continue
            hits, parts = [], []
            for name in (("alt",) if d["times_uln"] == 1 else ("alt", "ast")):     # the ketoconazole label names ALT only
                x = now.get(name)
                if x is None:
                    continue
                uln, own = (x.ref_high, True) if x.ref_high else (cfg["default_uln"][name], False)
                if is_above(x.value, x.comparator, d["times_uln"] * uln, d["at_least"]):
                    hits.append(x)
                    parts.append(f"{shown(x)} ({x.value / uln:.1f} x the {'' if own else 'default '}upper limit of {uln:g})")
            if hits:
                same = [y for y in meds if y.generic_name == m.generic_name]
                self._add(alerts, same, hits, severity=d["severity"], alert_type=AlertType.HEPATIC_DOSE,
                          title=f"Raised Liver Enzymes with {m.generic_name}: {', '.join(shown(x) for x in hits)}",
                          message=f"{'; '.join(parts)} with {m.generic_name}. {d['text']}",
                          rationale="Raised transaminases with a potentially hepatotoxic drug.",
                          sources=[d["source"]] + ([] if all(x.ref_high for x in hits) else [cfg["default_uln_source"]]),
                          issue="liver", rule_id=f"LAB-LIVER:{d['name']}")
