"""
Indication Consistency Checker (Diagnosis <-> Drug)
Complies with FSD §3.7 (Module M7.2) and BRD §8.3 (BR-022).
Evaluates whether prescribed medications match documented clinical diagnoses.

- supported / plausible : the knowledge base lists an indication matching a documented diagnosis;
                matched_diagnosis_id links the diagnosis.
- unsupported : ONLY when the knowledge base explicitly says the drug is not indicated for a
                documented diagnosis ("not_indicated_for" terms in the drug's knowledge entry).
                Routed to review.
- unknown     : everything else - unresolved drug, no knowledge entry, or a known drug whose entry
                does not link it to any documented diagnosis. Absence of evidence is not a mismatch,
                so "unknown" adds no review reason by itself (user decision 2026-11-26; A9).
Negated, family and historical diagnoses never support an indication. Suggested
(drug-inferred) diagnoses are excluded to avoid circular support.
"""

from typing import List
from src.nlp.text_utils import has_term
from src.schemas.canonical import NormalizedMedication, CodedDiagnosis, IndicationStatus, CodingStatus
from src.terminology.loader import get_rxnorm_catalog


class IndicationChecker:
    def __init__(self):
        self.catalog = get_rxnorm_catalog()

    def check_indications(
        self, medications: List[NormalizedMedication], diagnoses: List[CodedDiagnosis]
    ) -> List[NormalizedMedication]:
        supporting = [
            d for d in diagnoses
            if d.assertion.value in ("present", "possible")
            and d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED
        ]

        for med in medications:
            med.indication_check, med.matched_indication, med.matched_diagnosis_id = IndicationStatus.UNKNOWN, None, None
            entry = self.catalog.get_drug_by_generic(med.generic_name) if med.rxnorm_cui else None
            if entry is None:
                continue

            best_status, matched_ind, matched_diag = None, None, None
            # one knowledge lookup per drug, not per (drug, diagnosis) pair (RB-56); same answers
            matcher = getattr(self.catalog, "indication_matcher", None)
            check = matcher(med.generic_name) if matcher else (
                lambda text, g=med.generic_name: self.catalog.check_indication(g, text))
            for diag in supporting:
                diag_text = diag.concept_text or diag.documented_text
                status, ind = check(diag_text)
                if status == "supported":
                    best_status, matched_ind, matched_diag = IndicationStatus.SUPPORTED, ind, diag.id
                    break
                if status == "plausible" and best_status != IndicationStatus.PLAUSIBLE:
                    best_status, matched_ind, matched_diag = IndicationStatus.PLAUSIBLE, ind, diag.id

            if best_status is None:
                # Explicit negative knowledge only: the entry says the drug is not indicated for it.
                for diag in supporting:
                    diag_text = (diag.concept_text or diag.documented_text).lower()
                    hit = next((t for t in entry.get("not_indicated_for", [])
                                if has_term(diag_text, t.lower()) or has_term(t.lower(), diag_text)), None)
                    if hit:
                        best_status, matched_ind, matched_diag = IndicationStatus.UNSUPPORTED, hit, diag.id
                        break

            if best_status is not None:
                med.indication_check, med.matched_indication, med.matched_diagnosis_id = best_status, matched_ind, matched_diag

        return medications
