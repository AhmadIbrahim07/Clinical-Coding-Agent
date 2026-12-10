"""
Deterministic ICD Rule Engine & Specificity Query Generator
Complies with FSD §3.6 (Rule engine, Specificity check) and BRD §8.2 (BR-012, BR-013, BRU-1, BRU-2, BRU-3).
"""

from typing import List, Dict, Any, Tuple
from src.schemas.canonical import CodedDiagnosis, CodingStatus
from src.nlp.text_utils import has_term
from src.coding.companion import COMPANION_PREFIXES, classify, make_query
from src.coding.query_generator import generate_query
from src.terminology.loader import get_icd_catalog


class ICDRuleEngine:
    def __init__(self):
        self.catalog = get_icd_catalog()

    def validate_diagnoses(self, diagnoses: List[CodedDiagnosis], catalog=None) -> Tuple[List[CodedDiagnosis], List[str]]:
        """
        Applies deterministic ICD coding rules across all assigned top codes:
        - Excludes1 / Excludes2 violations
        - Code first / Use additional code sequencing
        - Non-leading clinician query suggestions for specificity gaps
        """
        top_codes = []
        coded = [d for d in diagnoses
                 # Drug-inferred suggestions are not part of the coded set (BR-015, rule 4).
                 if d.codes and d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED]
        coded.sort(key=lambda d: d.sequence if d.sequence is not None else 10_000)
        for d in coded:
            top_codes.append(d.codes[0].code)
            top_codes.extend(c.code for c in d.additional_codes)

        # 1. Terminology-level convention checks (Excludes1, Use additional code)
        cat = catalog if catalog is not None else self.catalog
        system_flags = cat.validate_rules(top_codes)

        # 2. Assign flags to individual diagnoses and collect queries
        clinician_queries = []

        for d in diagnoses:
            if not d.codes:
                continue
            top_cand = d.codes[0]
            code_entry = cat.get_code(top_cand.code) or {}

            # A category/header code is never a final code (RB-4): it needs more characters, so it is
            # never confirmed (plausibility.finalize_statuses) and a specificity query is raised below.
            if code_entry.get("billable") is False and d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED:
                if "non_billable_code" not in d.rule_flags:
                    d.rule_flags.append("non_billable_code")

            # Specificity gap -> non-leading clinician query (BR-012, C6); only for documented,
            # codable diagnoses (never for drug-inferred suggestions).
            if d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED and d.assertion.value in ("present", "possible"):
                q = generate_query(d, cat)
                if q is None and code_entry.get("specificity_query"):
                    q = {"diagnosis_id": d.id, "gap_type": "curated_specificity", "question": code_entry["specificity_query"],
                         "options": [], "compliance": "curated overlay query"}
                if q:
                    d.query = q
                    top_cand.clinician_query = q["question"]
                    if q["question"] not in clinician_queries:
                        clinician_queries.append(q["question"])
                    d.rule_flags.append("specificity_gap_query_recommended")

            # Check if this diagnosis has a specific rule violation in system_flags
            purposes = []
            for flag in system_flags:
                # Exact code token match: "E11.2" must not match a flag about "E11.22".
                if has_term(flag, top_cand.code):
                    if flag.startswith(COMPANION_PREFIXES):
                        # Missing companion: query when not documented, advisory when "if applicable",
                        # review only when documented but not coded (src/coding/companion.py).
                        c = classify(d, flag, diagnoses, cat)
                        d.rule_flags.append(c["flag"])
                        if c["purpose"]:
                            purposes.append(c["purpose"])
                        continue
                    d.rule_flags.append(flag)
                    if flag.startswith("EXCLUDES1"):
                        top_cand.status = CodingStatus.NEEDS_REVIEW
            if purposes:
                q = make_query(d, purposes)
                if q["question"] not in clinician_queries:
                    clinician_queries.append(q["question"])
                d.companion_query = q
                if not top_cand.clinician_query:
                    top_cand.clinician_query = q["question"]

        return diagnoses, clinician_queries
