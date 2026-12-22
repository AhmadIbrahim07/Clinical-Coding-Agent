"""
Clinical checks (C4). Deterministic; knowledge from data/knowledge/clinical_checks.json (cited).

- eGFR from creatinine/age/sex with the race-free CKD-EPI 2021 equation (Inker et al., NEJM 2021)
  when no eGFR is documented; marked egfr_source = calculated_ckd_epi_2021.
- Paediatric weight-based dosing: missing weight is flagged (never assumed); mg/kg limits applied
  where the knowledge base has them.
- Pregnancy: risk drugs in women of childbearing age need a documented pregnancy status.
- Hepatic caution, AGS Beers (age >= 65), therapeutic duplication (same ingredient; ATC level 4),
  serotonergic combinations, ISMP high-alert / controlled-substance flags, LASA pairs.
- QT combinations: no list is shipped (licensed source required) - reported, not approximated.
"""

import json
from itertools import combinations
from typing import Any, Dict, List, Optional, Tuple

from src.config import settings
from src.nlp.text_utils import drug_ingredients, drug_matches, has_any_term, normalize_drug_key
from src.nlp.units import convert
from src.schemas.canonical import AlertSeverity, AlertType, CodedDiagnosis, NormalizedMedication, SafetyAlert


def creatinine_mg_dl(value: float, unit: Optional[str]) -> float:
    u = (unit or "").lower().replace("µ", "u").replace("μ", "u")
    return value / 88.42 if "umol" in u else value


def ckd_epi_2021(scr_mg_dl: float, age: float, sex: str) -> float:
    """eGFR (mL/min/1.73 m2), CKD-EPI 2021 creatinine equation without race."""
    female = sex.lower().startswith("f")
    kappa, alpha = (0.7, -0.241) if female else (0.9, -0.302)
    ratio = scr_mg_dl / kappa
    egfr = 142 * min(ratio, 1) ** alpha * max(ratio, 1) ** -1.200 * 0.9938 ** age
    return round(egfr * (1.012 if female else 1.0), 1)


def cockcroft_gault(scr_mg_dl: float, age: float, sex: str, weight_kg: float) -> float:
    """Creatinine clearance (mL/min), Cockcroft and Gault 1976, actual body weight."""
    crcl = (140 - age) * weight_kg / (72 * scr_mg_dl)
    return round(crcl * (0.85 if sex.lower().startswith("f") else 1.0), 1)


def _ingredient_key(med: NormalizedMedication) -> frozenset:
    """Ingredients of a resolved drug. An unresolved name has no known ingredients: it is compared whole,
    so two unresolved lines never share an 'ingredient' through a token ("Cr /dL" + "RBS /dL" -> "dl")."""
    if not med.rxnorm_cui:
        name = normalize_drug_key(med.generic_name)
        return frozenset([name]) if name else frozenset()
    return drug_ingredients(med.generic_name)


class ClinicalChecks:
    def __init__(self, path=None):
        p = path or settings.KNOWLEDGE_DIR / "clinical_checks.json"
        self.k = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    # ------------------------------------------------------------------ vitals
    def enrich_vitals(self, vitals: Dict[str, Any]) -> List[str]:
        """Adds a calculated eGFR (CKD-EPI 2021) and CrCl (Cockcroft-Gault, actual body weight) when they are not
        documented. Adults only, and only from documented values. Returns review flags."""
        flags: List[str] = []
        if vitals.get("egfr") is not None:
            vitals.setdefault("egfr_source", "documented")
        if vitals.get("crcl") is not None:
            vitals.setdefault("crcl_source", "documented")
        scr, age, sex = vitals.get("creatinine"), vitals.get("age_years"), vitals.get("gender")
        if scr is None or age is None or not sex or age < 18:
            return flags
        mg, calculated = creatinine_mg_dl(scr, vitals.get("creatinine_unit")), False
        if vitals.get("egfr") is None:
            vitals["egfr"], vitals["egfr_source"], calculated = ckd_epi_2021(mg, age, sex), "calculated_ckd_epi_2021", True
        if vitals.get("crcl") is None and vitals.get("weight_kg"):
            vitals["crcl"] = cockcroft_gault(mg, age, sex, vitals["weight_kg"])
            vitals["crcl_source"], calculated = "calculated_cockcroft_gault", True
        if calculated and "creatinine" in vitals.get("units_inferred", []):
            flags.append("egfr_from_inferred_creatinine_unit")
        return flags

    def _effective(self) -> Dict[str, Any]:
        """Phase I: the curated file only when allowed (signed off in pharmacist_reviewed mode), plus
        pharmacist-approved pregnancy / lactation rules."""
        from src.knowledge import runtime
        k = dict(self.k) if runtime.curated_allowed("clinical_checks.json") else {}
        snap = runtime.current()
        preg = dict(k.get("pregnancy", {}))
        preg.setdefault("childbearing_age_years", [12, 55])
        preg.setdefault("source_reference", "pharmacist-reviewed knowledge base")
        preg["drugs"] = {**preg.get("drugs", {}), **snap.population("pregnancy")}
        k["pregnancy"] = preg
        k["lactation_rules"] = snap.population("lactation")
        return k

    # ------------------------------------------------------------------ checks
    def run(self, meds: List[NormalizedMedication], diagnoses: List[CodedDiagnosis],
            vitals: Dict[str, Any], existing: List[SafetyAlert]) -> Tuple[List[SafetyAlert], List[str]]:
        alerts: List[SafetyAlert] = []
        flags: List[str] = []
        k = self._effective()

        def add(med_list, alert):
            alerts.append(alert)
            for m in med_list:
                m.alerts.append(alert)

        age = vitals.get("age_years")
        sex = (vitals.get("gender") or "").lower()
        weight = vitals.get("weight_kg")

        # Paediatric weight-based dosing
        ped = k.get("paediatric_dosing", {})
        if age is not None and age < ped.get("paediatric_age_below_years", 18) and meds:
            if weight is None:
                flags.append("weight_not_documented_for_paediatric_dosing")
            for m in meds:
                lim = next((v for name, v in ped.get("drugs", {}).items() if drug_matches(m.generic_name, name)), None)
                if lim is None:
                    if "paediatric_dose_reference_unavailable" not in flags:
                        flags.append("paediatric_dose_reference_unavailable")
                    continue
                if weight is None or m.dose.value is None:
                    continue
                per_unit = convert(m.dose.value, m.dose.unit, "mg")
                if per_unit is None:
                    continue
                per_dose = per_unit * (m.units_per_dose or 1)
                daily = per_dose * m.doses_per_day if m.doses_per_day else None
                over = []
                if per_dose / weight > lim["max_mg_per_kg_dose"]:
                    over.append(f"{per_dose / weight:.1f} mg/kg per dose > {lim['max_mg_per_kg_dose']} mg/kg")
                if daily is not None and daily / weight > lim["max_mg_per_kg_day"]:
                    over.append(f"{daily / weight:.1f} mg/kg/day > {lim['max_mg_per_kg_day']} mg/kg/day")
                if over:
                    add([m], SafetyAlert(
                        alert_type=AlertType.MAX_DOSE, severity=AlertSeverity.MAJOR,
                        title=f"Paediatric Dose Exceeded: {m.generic_name} ({weight:g} kg)",
                        message=f"Weight-based limit exceeded for a {age:g}-year-old weighing {weight:g} kg: " + "; ".join(over) + ".",
                        implicated_drugs=[m.generic_name], clinical_rationale="Paediatric dosing is weight-based.",
                        source_reference=ped["source_reference"], action_required=True))

        # Pregnancy
        preg = k.get("pregnancy", {})
        lo, hi = preg.get("childbearing_age_years", [12, 55])
        status, test = vitals.get("pregnancy_status"), vitals.get("pregnancy_test")
        why = "Documented pregnancy."
        if test and status and (test == "positive") != (status == "pregnant"):
            flags.append("pregnancy_status_conflicts_with_test")
        if test == "positive" and status != "pregnant":     # treated as pregnant for safety; the status field is untouched
            status, why = "pregnant", "Positive pregnancy test."
        elif test == "negative" and status is None:
            status = "not_pregnant"
        could_be = (sex.startswith("f") and (age is None or lo <= age <= hi))
        for m in meds:
            info = next((v for name, v in preg.get("drugs", {}).items() if drug_matches(m.generic_name, name)), None)
            if info is None:
                continue
            if status == "pregnant":
                add([m], SafetyAlert(
                    alert_type=AlertType.PREGNANCY_LACTATION, severity=AlertSeverity(info["severity"]),
                    title=f"Pregnancy Risk: {m.generic_name}", message=info["text"], implicated_drugs=[m.generic_name],
                    clinical_rationale=why, issue="pregnancy",
                    source_reference=info.get("source_reference", preg["source_reference"])))
            elif info["severity"] not in ("major", "contraindicated"):
                continue                        # a moderate rule (statins) does not ask for a pregnancy status
            elif status is None and could_be:
                flags.append("pregnancy_status_not_documented")
            elif status is None and not sex:
                flags.append("sex_not_documented_pregnancy_risk_drug")

        # Lactation (Phase I: pharmacist-approved rules only; no curated lactation list exists)
        if vitals.get("lactation_status") == "lactating":
            for m in meds:
                info = next((v for name, v in k.get("lactation_rules", {}).items() if drug_matches(m.generic_name, name)), None)
                if info:
                    add([m], SafetyAlert(
                        alert_type=AlertType.PREGNANCY_LACTATION, severity=AlertSeverity(info["severity"]),
                        title=f"Lactation Risk: {m.generic_name}", message=info["text"], implicated_drugs=[m.generic_name],
                        clinical_rationale="Documented breastfeeding.", source_reference=info["source_reference"]))

        # Hepatic
        hep = k.get("hepatic", {})
        liver = any(d.assertion.value in ("present", "possible") and
                    has_any_term(d.concept_text or d.documented_text, hep.get("condition_terms", []))
                    for d in diagnoses)
        if liver:
            for m in meds:
                info = next((v for name, v in hep.get("drugs", {}).items() if drug_matches(m.generic_name, name)), None)
                if info:
                    add([m], SafetyAlert(
                        alert_type=AlertType.HEPATIC_DOSE, severity=AlertSeverity(info["severity"]),
                        title=f"Hepatic Impairment Caution: {m.generic_name}", message=info["text"],
                        implicated_drugs=[m.generic_name], clinical_rationale="Liver disease documented.",
                        source_reference=hep["source_reference"], action_required=True))

        # Beers (older adults)
        beers = k.get("beers", {})
        if age is not None and age >= beers.get("age_years", 65):
            for m in meds:
                if any(drug_matches(m.generic_name, b) for b in beers.get("drugs", [])):
                    add([m], SafetyAlert(
                        alert_type=AlertType.BEERS_GERIATRIC, severity=AlertSeverity.MODERATE,
                        title=f"AGS Beers Criteria: {m.generic_name}",
                        message=f"Potentially inappropriate in older adults (age {age:g}): cognitive impairment, delirium, falls.",
                        implicated_drugs=[m.generic_name], clinical_rationale="AGS Beers Criteria.",
                        source_reference=beers["source_reference"], action_required=False))

        # Therapeutic duplication
        for a, b in combinations(meds, 2):
            ka, kb = _ingredient_key(a), _ingredient_key(b)
            if ka and ka & kb:
                same = ", ".join(sorted(ka & kb))
                add([a, b], SafetyAlert(
                    alert_type=AlertType.THERAPEUTIC_DUPLICATION, severity=AlertSeverity.MAJOR,
                    title=f"Duplicate Ingredient: {a.raw_text} + {b.raw_text}",
                    message=f"Both prescriptions contain {same}; combined dose may exceed safe limits.",
                    implicated_drugs=[a.generic_name, b.generic_name],
                    clinical_rationale="Same active ingredient prescribed twice (RxNorm ingredient match).",
                    source_reference="RxNorm ingredient normalization"))
            elif a.atc_code and b.atc_code and len(a.atc_code) >= 5 and a.atc_code[:5] == b.atc_code[:5]:
                add([a, b], SafetyAlert(
                    alert_type=AlertType.THERAPEUTIC_DUPLICATION, severity=AlertSeverity.MODERATE,
                    title=f"Therapeutic Duplication: {a.generic_name} + {b.generic_name}",
                    message=f"Same ATC chemical subgroup {a.atc_code[:5]} (level 4): review need for both.",
                    implicated_drugs=[a.generic_name, b.generic_name],
                    clinical_rationale="ATC level-4 duplication.",
                    source_reference="WHO ATC/DDD classification (level 4 chemical subgroup)", action_required=False))

        # Serotonergic combinations not already covered by a DDI alert
        sero = k.get("serotonergic", {})
        members = [m for m in meds if any(drug_matches(m.generic_name, s) for s in sero.get("drugs", []))]
        for a, b in combinations(members, 2):
            covered = any(a.generic_name in x.implicated_drugs and b.generic_name in x.implicated_drugs
                          and x.alert_type == AlertType.DDI for x in existing)
            if not covered:
                add([a, b], SafetyAlert(
                    alert_type=AlertType.DDI, severity=AlertSeverity.MAJOR,
                    title=f"Serotonin Syndrome Risk: {a.generic_name} + {b.generic_name}",
                    message="Two serotonergic drugs prescribed together; risk of serotonin syndrome. Avoid or monitor closely.",
                    implicated_drugs=[a.generic_name, b.generic_name],
                    clinical_rationale="Serotonergic class combination.", source_reference=sero["source_reference"]))

        # High-alert / controlled substances (informational; routing already enforces review, BRU-6)
        from src.terminology.loader import get_rxnorm_catalog
        rx = get_rxnorm_catalog()
        # One alert per drug per document (KG-005, I8): every risk class of the drug and every line it is
        # prescribed on are merged into that alert.
        by_drug: Dict[str, List[Any]] = {}
        for m in meds:
            if m.rxnorm_cui:
                by_drug.setdefault(m.generic_name.lower(), []).append(m)
        for group in by_drug.values():
            m0 = group[0]
            know = rx.get_drug_by_generic(m0.generic_name)
            classes = (know or {}).get("risk_classes", [])
            if not classes:
                continue
            labels, parts, sources = [], [], []
            for rc in classes:
                label = "Controlled substance" if rc["class"] == "controlled" else "ISMP high-alert medication"
                labels.append(label)
                parts.append(f"{label} ({rc.get('jurisdiction', 'any')})")
                sources.append(rc["source_reference"])
            evidence = [e for m in group for e in m.evidence]
            add(group, SafetyAlert(
                alert_type=AlertType.HIGH_ALERT, severity=AlertSeverity.MINOR,
                title=f"{' / '.join(dict.fromkeys(labels))}: {m0.generic_name}",
                message=f"{'; '.join(dict.fromkeys(parts))}: verify dose, indication and monitoring; mandatory review applies.",
                implicated_drugs=[m0.generic_name], clinical_rationale="; ".join(dict.fromkeys(labels)),
                source_reference=" | ".join(dict.fromkeys(sources)), action_required=False, evidence=evidence))

        # Look-alike / sound-alike
        lasa = k.get("lasa", {})
        for m in meds:
            for x, y in lasa.get("pairs", []):
                other = y if drug_matches(m.generic_name, x) else (x if drug_matches(m.generic_name, y) else None)
                if other:
                    add([m], SafetyAlert(
                        alert_type=AlertType.LASA, severity=AlertSeverity.MINOR,
                        title=f"Look-alike/Sound-alike: {m.generic_name}",
                        message=f"{m.generic_name} is easily confused with {other}; confirm the intended drug.",
                        implicated_drugs=[m.generic_name], clinical_rationale="ISMP confused drug names.",
                        source_reference=lasa["source_reference"], action_required=False))

        return alerts, list(dict.fromkeys(flags))
