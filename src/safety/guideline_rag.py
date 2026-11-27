"""
Clinical Guideline Concordance & Evidence Retrieval Engine
Complies with FSD §3.7 (Module M7.5) and BRD §8.3 (BR-025, BR-026).
Compares extracted treatment items against evidence-based clinical guidelines and generates citations.
"""

import json
from typing import List, Dict, Any, Optional
from pathlib import Path
from src.schemas.canonical import (
    CodedDiagnosis, NormalizedMedication, TreatmentPlan
)
from src.config import settings
from src.nlp.text_utils import has_term, drug_matches
from src.coding.retriever import is_codable


class GuidelineRAGEngine:
    def __init__(self, guidelines_path: Optional[Path] = None):
        self.guidelines_path = guidelines_path or (settings.GUIDELINE_DIR / "clinical_guidelines.json")
        self.guidelines: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        if not self.guidelines_path.exists():
            return
        with open(self.guidelines_path, "r", encoding="utf-8") as f:
            self.guidelines = json.load(f)

    def evaluate_treatment_concordance(
        self,
        diagnoses: List[CodedDiagnosis],
        medications: List[NormalizedMedication],
        investigations: List[str],
        advice: List[str]
    ) -> TreatmentPlan:
        """
        Assesses concordance between prescribed therapy and authoritative guidelines.
        """
        matched_refs = []
        concordance_verdicts = []

        active_codes = []
        for d in diagnoses:
            if is_codable(d) and d.codes and d.status.value != "suggested_not_documented":
                active_codes.append(d.codes[0].code)

        med_names = [m.generic_name.lower() for m in medications]
        lifestyle_items = list(advice)
        investigation_items = list(investigations)

        for g in self.guidelines:
            # Check if diagnosis matches
            matches_guideline = False
            for prefix in g.get("icd_prefixes", []):
                if any(c.startswith(prefix) for c in active_codes):
                    matches_guideline = True
                    break

            if not matches_guideline:
                continue

            matched_refs.append(f"{g['guideline_title']} ({g['citation']})")

            # Check first line therapy presence
            first_line = [f for f in g.get("first_line_therapy", []) if not has_term(f, "lifestyle")]
            has_first_line = any(drug_matches(m.generic_name, fl) or has_term(m.generic_name, fl)
                                 for m in medications for fl in first_line)

            if has_first_line:
                concordance_verdicts.append("concordant")
            else:
                concordance_verdicts.append("partially_concordant")

            # Suggest guideline investigations if not already ordered (for clinician consideration)
            for inv in g.get("investigations_recommended", []):
                if not any(has_term(item, inv) for item in investigation_items):
                    investigation_items.append(f"[Guideline Recommended] {inv}")

            # Add guideline lifestyle advice
            for ls in g.get("lifestyle_advice", []):
                if not any(has_term(item, ls) for item in lifestyle_items):
                    lifestyle_items.append(ls)

        overall_alignment = "concordant" if "concordant" in concordance_verdicts else ("partially_concordant" if concordance_verdicts else "not_found")

        return TreatmentPlan(
            medications=medications,
            investigations=investigation_items,
            procedures=[],
            lifestyle_advice=lifestyle_items,
            follow_up_interval="3 months" if "concordant" in concordance_verdicts else None,
            guideline_alignment=overall_alignment,
            references=matched_refs
        )
