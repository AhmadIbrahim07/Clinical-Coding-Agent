"""
Dose, Renal, and Drug-Disease Contraindication Checker
Complies with FSD §3.7 (Module M7.3, M7.4) and BRD §8.3 (BR-023, BR-024).
"""

import json
from typing import List, Dict, Any, Optional
from pathlib import Path
from src.schemas.canonical import (
    NormalizedMedication, CodedDiagnosis, SafetyAlert, AlertType, AlertSeverity
)
from src.config import settings
from src.terminology.loader import get_rxnorm_catalog
from src.nlp.text_utils import has_term, drug_matches
from src.nlp.units import convert
from src.safety.lab_checks import PHASE, citations, has_renal_rules, renal_finding

# Subset of AGS Beers Criteria (2023 update) strong-anticholinergic / benzodiazepine entries.
BEERS_DRUGS = ["diphenhydramine", "diazepam", "lorazepam", "alprazolam", "amitriptyline"]


class DoseAndContraindicationChecker:
    def __init__(self, contraindications_path: Optional[Path] = None):
        self.ci_path = contraindications_path or (settings.SAFETY_DIR / "contraindications.json")
        self.ci_rules: List[Dict[str, Any]] = []
        self.rx_catalog = get_rxnorm_catalog()
        self._load()

    def _load(self):
        if not self.ci_path.exists():
            return
        with open(self.ci_path, "r", encoding="utf-8") as f:
            self.ci_rules = json.load(f)

    def check_all(
        self,
        medications: List[NormalizedMedication],
        diagnoses: List[CodedDiagnosis],
        vitals_labs: Dict[str, Any]
    ) -> List[SafetyAlert]:
        """
        Executes dose limit checks, renal adjustment checks, and drug-disease contraindications.
        """
        alerts: List[SafetyAlert] = []

        patient_egfr = vitals_labs.get("egfr")
        patient_age = vitals_labs.get("age")

        # 1. Max daily dose (unit-aware, BR-023) and 2. renal thresholds - independent checks
        for med in medications:
            drug_entry = self.rx_catalog.get_drug_by_generic(med.generic_name) if med.rxnorm_cui else None
            # Label-cited renal rules (ADR 0007) replace the unverified catalogue thresholds of the same drug. A
            # pharmacist-reviewed threshold wins over both.
            reviewed = any((drug_entry or {}).get(k) for k in ("renal_source", "renal_warning_source"))
            by_label = bool(med.rxnorm_cui) and not reviewed and has_renal_rules(med.generic_name)
            if by_label:
                self._check_renal_rules(med, vitals_labs, alerts)
            if not drug_entry:
                continue  # unresolved drugs are routed to hold_verify_prescriber
            self._check_max_dose(med, drug_entry, alerts)
            if not by_label:
                self._check_renal(med, drug_entry, patient_egfr, alerts)

        # 3. Check Drug-Disease Contraindications
        # Conditions relevant to contraindication screening: present, possible and
        # historical (a past condition can still contraindicate a drug). Absent and
        # family-history conditions are excluded.
        relevant = [d for d in diagnoses
                    if d.assertion.value in ("present", "possible", "historical")]
        diag_texts = [(d.concept_text or d.documented_text) for d in relevant]
        diag_codes = [d.codes[0].code for d in relevant if d.codes]

        for ci in self._active_ci_rules():
            matching_meds = [m for m in medications if drug_matches(m.generic_name, ci["drug"])]
            if not matching_meds:
                continue

            # Check if patient has any contraindicated conditions
            ci_matched = False
            matched_cond_name = ""

            for cond in ci.get("contraindicated_conditions", []):
                if any(has_term(t, cond) for t in diag_texts):
                    ci_matched = True
                    matched_cond_name = cond
                    break

            for code in ([] if ci_matched else ci.get("condition_codes", [])):
                if any(c.startswith(code) for c in diag_codes):
                    ci_matched = True
                    matched_cond_name = code
                    break

            # Special check for renal impairment contraindication via eGFR lab value
            if not ci_matched and patient_egfr is not None and patient_egfr < 30:
                if any(has_term(c, term) for c in ci.get("contraindicated_conditions", [])
                       for term in ("ckd stage 4", "severe renal impairment")):
                    ci_matched = True
                    matched_cond_name = f"eGFR {patient_egfr} mL/min"

            if ci_matched:
                severity = AlertSeverity(ci["severity"])
                alert = SafetyAlert(
                    alert_type=AlertType.DRUG_DISEASE,
                    severity=severity,
                    title=f"Drug-Disease Contraindication: {ci['drug']} with {matched_cond_name}",
                    message=ci["message"],
                    implicated_drugs=[ci["drug"]],
                    implicated_conditions=[matched_cond_name],
                    clinical_rationale=ci["clinical_rationale"],
                    source_reference=ci["source_reference"],
                    rule_id=f"CI:{ci['drug']}:{ci.get('title', '')}",
                    action_required=True
                )
                alerts.append(alert)
                for med in matching_meds:
                    med.alerts.append(alert)

        # 4. Geriatric Beers criteria: moved to src/safety/clinical_checks.py (cited data file, C4)

        return alerts

    def _active_ci_rules(self) -> List[Dict[str, Any]]:
        """Phase I: curated file when allowed, plus pharmacist-approved contraindication rules."""
        from src.knowledge import runtime
        rules = list(self.ci_rules) if runtime.curated_allowed("contraindications.json") else []
        return rules + runtime.current().contraindication_rules()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _add(med: NormalizedMedication, alert: SafetyAlert, alerts: List[SafetyAlert]):
        alerts.append(alert)
        med.alerts.append(alert)

    # Routes whose mg totals are compared against one another for a max-daily-dose screen (systemic doses);
    # any other route (sublingual, topical, inhaled ...) only meets a limit written for that route.
    _SYSTEMIC_ROUTES = frozenset(("oral", "intravenous", "intramuscular", "subcutaneous", "enteral"))

    @classmethod
    def _route_group(cls, route: Optional[str]) -> Optional[str]:
        r = (route or "").strip().lower() or None
        return "systemic" if r in cls._SYSTEMIC_ROUTES else r

    def _check_max_dose(self, med: NormalizedMedication, drug_entry: Dict[str, Any], alerts: List[SafetyAlert]):
        max_dose = drug_entry.get("max_daily_dose_mg")
        if not max_dose or med.dose.value is None:
            return  # missing dose is flagged by the parser and routed to hold
        # The catalog limit belongs to the drug's default route (nitroglycerin: 5 mg/day sublingual). A
        # prescription on another route is not checked against it; the unchecked dose is flagged, never silent.
        limit_route = drug_entry.get("max_dose_route") or drug_entry.get("default_route")
        if med.route and limit_route and self._route_group(med.route) != self._route_group(limit_route):
            flag = f"max_dose_reference_not_for_route:{med.route} (limit is for {limit_route})"
            if flag not in med.parse_flags:
                med.parse_flags.append(flag)
            return
        ref_unit = "mg"
        per_unit = convert(med.dose.value, med.dose.unit, ref_unit)
        if per_unit is None:
            # Unit mismatch (e.g. mL without concentration, IU) - alert, never skip (A4).
            if "dose_unit_unverifiable" not in med.parse_flags:
                med.parse_flags.append("dose_unit_unverifiable")
            self._add(med, SafetyAlert(
                alert_type=AlertType.DOSE_UNVERIFIABLE,
                severity=AlertSeverity.MODERATE,
                title=f"Dose Not Verifiable: {med.generic_name} ({med.dose.raw_text})",
                message=(f"Dose unit '{med.dose.unit}' cannot be converted to the reference unit "
                         f"'{ref_unit}' for the maximum daily dose check (max {max_dose} {ref_unit}/day). "
                         "Verify strength/concentration with the prescriber."),
                implicated_drugs=[med.generic_name],
                clinical_rationale="Maximum-dose check could not be performed; unit is not convertible.",
                source_reference="UCUM unit conversion; catalog max daily dose",
                action_required=True,
            ), alerts)
            return

        units = med.units_per_dose if med.units_per_dose is not None else 1.0
        per_admin = per_unit * units
        if med.daily_units is not None and med.units_per_dose is None:
            daily_units = med.daily_units           # schedule 2-0-1 -> 3 units/day
        elif med.doses_per_day is not None:
            daily_units = units * med.doses_per_day
        else:
            daily_units = None

        if daily_units is None:
            # Frequency missing or plain PRN: daily total not computable. Still catch a
            # single administration that exceeds the daily maximum.
            if "daily_dose_not_computable" not in med.parse_flags:
                med.parse_flags.append("daily_dose_not_computable")
            if per_admin <= max_dose:
                return
            total, basis = per_admin, "single administration"
        else:
            total = per_unit * daily_units
            basis = f"{per_unit:g} {ref_unit} x {daily_units:g} units/day"

        if total > max_dose:
            self._add(med, SafetyAlert(
                alert_type=AlertType.MAX_DOSE,
                severity=AlertSeverity.MAJOR,
                title=f"Max Daily Dose Exceeded: {med.generic_name}",
                message=(f"Calculated daily dose of {med.generic_name} ({total:g} {ref_unit}/day; {basis}) "
                         f"exceeds maximum recommended daily limit of {max_dose} {ref_unit}/day."),
                implicated_drugs=[med.generic_name],
                clinical_rationale=f"Total daily dose {total:g} {ref_unit}/day > max daily limit {max_dose} {ref_unit}/day.",
                source_reference=drug_entry.get("max_dose_source", "FDA Approved Dosing / Lexicomp"),
                action_required=True
            ), alerts)

    def _check_renal_rules(self, med: NormalizedMedication, vitals: Dict[str, Any], alerts: List[SafetyAlert]):
        """Applies data/knowledge/lab_rules.json `renal`."""
        f = renal_finding(med.generic_name, vitals)
        if f is None:
            return
        name = {"egfr": "eGFR", "crcl": "CrCl"}
        value = f"{name[f['used']]} {f['comparator']}{f['value']:g} mL/min"
        notes = [f["text"], PHASE[f["phase"]]]
        if f["used"] != f["measure"]:
            notes.append(f"The label uses {name[f['measure']]}; {name[f['used']]} is used in place of it here.")
        if vitals.get(f"{f['used']}_source", "").startswith("calculated"):
            notes.append(f"{name[f['used']]} was calculated from creatinine"
                         + (", with actual body weight." if f["used"] == "crcl" else "."))
        severe = f["severity"] != "moderate"
        self._add(med, SafetyAlert(
            alert_type=AlertType.RENAL_DOSE, severity=AlertSeverity(f["severity"]),
            title=(f"Renal Contraindication: {med.generic_name} ({value})" if severe
                   else f"Renal Dose Adjustment Recommended: {med.generic_name} ({value})"),
            message=f"{value}. " + " ".join(notes), implicated_drugs=[med.generic_name],
            clinical_rationale=f"{value} is {'at or ' if f['inclusive'] else ''}below the label threshold of {f['limit']} mL/min.",
            source_reference=citations([f["source"]]), action_required=severe, rule_id=f"RENAL:{f['drug']}"), alerts)

    def _check_renal(self, med: NormalizedMedication, drug_entry: Dict[str, Any],
                     patient_egfr: Optional[float], alerts: List[SafetyAlert]):
        if patient_egfr is None:
            return
        renal_ci = drug_entry.get("renal_contraindication_egfr")
        renal_warn = drug_entry.get("renal_warning_egfr")
        if renal_ci and patient_egfr < renal_ci:
            self._add(med, SafetyAlert(
                alert_type=AlertType.RENAL_DOSE,
                severity=AlertSeverity.CONTRAINDICATED,
                title=f"Renal Contraindication: {med.generic_name} (eGFR {patient_egfr} mL/min)",
                message=f"{med.generic_name} is contraindicated when eGFR is below {renal_ci} mL/min/1.73m² (current: {patient_egfr} mL/min). Risk of toxic accumulation.",
                implicated_drugs=[med.generic_name],
                clinical_rationale=f"Patient eGFR {patient_egfr} < contraindication threshold {renal_ci}.",
                source_reference=drug_entry.get("renal_source", "FDA Renal Dosing Guidelines"),
                action_required=True
            ), alerts)
        elif renal_warn and patient_egfr < renal_warn:
            self._add(med, SafetyAlert(
                alert_type=AlertType.RENAL_DOSE,
                severity=AlertSeverity.MODERATE,
                title=f"Renal Dose Adjustment Recommended: {med.generic_name}",
                message=f"Patient eGFR is {patient_egfr} mL/min/1.73m² (below warning threshold {renal_warn} mL/min). Consider dose reduction or renal monitoring.",
                implicated_drugs=[med.generic_name],
                clinical_rationale=f"Patient eGFR {patient_egfr} < warning threshold {renal_warn}.",
                source_reference=drug_entry.get("renal_warning_source", "FDA Package Insert / KDIGO"),
                action_required=False
            ), alerts)
