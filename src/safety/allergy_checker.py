"""
Drug-Allergy & Cross-Reactivity Checker
Complies with FSD §3.7 (Module M7.4) and BRD §8.3 (BR-024).
Evaluates patient documented allergies against prescribed drugs and cross-reactive classes.
Matching is word-boundary on allergy text and exact on normalized drug ingredients (rule 11).
"""

import json
from typing import List, Dict, Any, Optional, Set, Tuple
from pathlib import Path
from src.schemas.canonical import NormalizedMedication, SafetyAlert, AlertType, AlertSeverity
from src.config import settings
from src.nlp.text_utils import has_term, drug_matches


class AllergyChecker:
    def __init__(self, rules_path: Optional[Path] = None):
        self.rules_path = rules_path or (settings.SAFETY_DIR / "allergy_cross_reactivity.json")
        self.rules: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        if not self.rules_path.exists():
            return
        with open(self.rules_path, "r", encoding="utf-8") as f:
            self.rules = json.load(f)

    def check_allergies(self, medications: List[NormalizedMedication], allergies: List[str]) -> List[SafetyAlert]:
        """
        Scans prescribed medications against patient allergy list.
        """
        alerts: List[SafetyAlert] = []
        if not allergies or not medications:
            return alerts
        from src.knowledge import runtime            # Phase I: unsigned file is off (and flagged) in reviewed mode
        rules = self.rules if runtime.curated_allowed("allergy_cross_reactivity.json") else []

        # (med id, allergen key) pairs already alerted, to avoid duplicates when an
        # allergy matches both a class rule and the drug name directly.
        emitted: Set[Tuple[str, str]] = set()

        def emit(med: NormalizedMedication, key: str, alert: SafetyAlert):
            if (med.id, key) in emitted:
                return
            emitted.add((med.id, key))
            alert.rule_id = "allergy:" + key      # direct / cross / same-substance are different rules (BRU-4)
            alerts.append(alert)
            med.alerts.append(alert)

        for allergy_raw in allergies:
            allergy_str = allergy_raw.strip()
            if not allergy_str:
                continue

            for rule in rules:
                if not any(has_term(allergy_str, alias) for alias in rule.get("aliases", [])):
                    continue
                direct_members = rule.get("direct_members", [])
                cross_reactive = rule.get("cross_reactive_groups", [])

                for med in medications:
                    # 1. Direct allergy match (e.g., Amoxicillin for Penicillin allergy)
                    if any(drug_matches(med.generic_name, dm) for dm in direct_members):
                        emit(med, "direct:" + rule["allergen_group"], SafetyAlert(
                            alert_type=AlertType.DRUG_ALLERGY,
                            severity=AlertSeverity.CONTRAINDICATED,
                            title=f"Critical Drug-Allergy Conflict: {med.generic_name}",
                            message=f"Patient has documented allergy to '{allergy_str}'. Prescribed medication '{med.generic_name}' is a direct member of the {rule['allergen_group'].capitalize()} class. Risk of severe anaphylaxis/hypersensitivity.",
                            implicated_drugs=[med.generic_name],
                            clinical_rationale=f"Direct allergen-drug match in {rule['allergen_group']} class.",
                            source_reference=rule.get("source_reference", "ISMP / AAAAI Practice Parameters for Drug Allergy"),
                            action_required=True
                        ))
                        continue

                    # 2. Cross-reactivity check (e.g., Cephalosporin for Penicillin allergy)
                    for cr in cross_reactive:
                        if any(drug_matches(med.generic_name, d) for d in cr.get("drugs", [])):
                            emit(med, "cross:" + rule["allergen_group"] + ":" + cr["class_name"], SafetyAlert(
                                alert_type=AlertType.DRUG_ALLERGY,
                                severity=AlertSeverity(cr.get("severity", "major")),
                                title=f"Allergy Cross-Reactivity Risk: {med.generic_name}",
                                message=cr["message"],
                                implicated_drugs=[med.generic_name],
                                clinical_rationale=f"Cross-reactivity between {rule['allergen_group']} allergy and {cr['class_name']}.",
                                source_reference=cr.get("source_reference", "AAAAI / Joint Task Force on Practice Parameters"),
                                action_required=True
                            ))

            # 3. Allergen named as a specific drug not covered by a class rule
            #    (e.g. "allergic to ciprofloxacin" with ciprofloxacin prescribed).
            for med in medications:
                if drug_matches(med.generic_name, allergy_str) or (
                    med.extracted_brand and has_term(allergy_str, med.extracted_brand)
                ):
                    emit(med, "same:" + allergy_str.lower(), SafetyAlert(
                        alert_type=AlertType.DRUG_ALLERGY,
                        severity=AlertSeverity.CONTRAINDICATED,
                        title=f"Critical Drug-Allergy Conflict: {med.generic_name}",
                        message=f"Patient has documented allergy to '{allergy_str}', and '{med.generic_name}' is prescribed.",
                        implicated_drugs=[med.generic_name],
                        clinical_rationale="Prescribed drug is the documented allergen.",
                        source_reference="Documented patient allergy (same substance)",
                        action_required=True
                    ))

        return alerts
