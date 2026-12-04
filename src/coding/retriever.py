"""
ICD Candidate Retriever & Inferred Diagnosis Handler
Complies with FSD §3.6 (Candidate generation, FR-601) and BRD §8.2 (BR-010, BR-015).
"""

import re
from typing import List, Dict, Any, Optional
from src.schemas.canonical import (
    CodedDiagnosis, CodeCandidate, CodingStatus, AssertionType, EvidenceSpan, NormalizedMedication
)
from src.terminology.loader import get_icd_catalog
from src.config import settings
from src.nlp.text_utils import has_any_term, drug_matches
from src.nlp.preprocessor import expand_condition_abbreviations

DIABETES_INFERENCE_TERMS = ["diabetes", "diabetic", "diabetes mellitus", "t2dm", "t2d", "t1dm", "t1d",
                            "dm", "dm2", "niddm", "iddm", "prediabetes", "pcos", "polycystic ovary syndrome"]
THYROID_INFERENCE_TERMS = ["thyroid", "hypothyroid", "hypothyroidism", "thyroidectomy", "hashimoto",
                           "hashimoto's thyroiditis", "myxedema"]


def is_codable(diagnosis: CodedDiagnosis) -> bool:
    """Whether a documented diagnosis may receive ICD codes as an active condition."""
    if diagnosis.assertion == AssertionType.PRESENT:
        return True
    if diagnosis.assertion == AssertionType.POSSIBLE:
        return settings.UNCERTAIN_DIAGNOSIS_POLICY == "code_as_confirmed"
    return False


class ICDRetriever:
    def __init__(self):
        self.catalog = get_icd_catalog()

    def retrieve_for_diagnosis(self, diagnosis: CodedDiagnosis, catalog=None) -> List[CodeCandidate]:
        """
        Retrieves top ranked ICD-10-CM candidate codes for a documented diagnosis.
        Enforces BRU-2: Negated (absent) conditions are never assigned active codes.
        """
        if not is_codable(diagnosis):
            # Negated, historical, family, hypothetical or (per policy) uncertain
            # conditions are never coded as active (BRU-2, BR-006, FR-402).
            return []

        cat = catalog if catalog is not None else self.catalog
        doc_text = diagnosis.concept_text or diagnosis.documented_text
        if not re.search(r"[A-Za-z]{2,}", doc_text):
            # No word at all (e.g. OCR of score marks "+ 7"): numbers alone matched NIHSS codes
            # R29.7xx. Never code such a mention; a coder must look at it.
            if "no_codable_words" not in diagnosis.rule_flags:
                diagnosis.rule_flags.append("no_codable_words")
            return []
        candidates_raw = self._search(cat, doc_text)
        # B4 cut-off: drop weak candidates, cap at top-N. If nothing survives, the diagnosis
        # stays uncoded and is flagged for a coder (abstain over guess).
        min_score = settings.ICD_MIN_CANDIDATE_SCORE
        adj = 0.85 if diagnosis.assertion == AssertionType.POSSIBLE else 1.0
        candidates_raw = [c for c in candidates_raw if c["score"] * adj >= min_score][:settings.ICD_MAX_CANDIDATES]
        if not candidates_raw and "no_code_candidate_above_threshold" not in diagnosis.rule_flags:
            diagnosis.rule_flags.append("no_code_candidate_above_threshold")

        candidates: List[CodeCandidate] = []
        for rank, cand in enumerate(candidates_raw, start=1):
            code_str = cand["code"]
            code_entry = cat.get_code(code_str) or {}
            
            # Initial confidence based on matching score
            conf = cand["score"]
            if diagnosis.assertion == AssertionType.POSSIBLE:
                conf = round(conf * 0.85, 3)

            # Determine initial status
            status = CodingStatus.CONFIRMED if conf >= 0.90 else CodingStatus.NEEDS_REVIEW

            # Specificity query if available
            spec_query = code_entry.get("specificity_query")

            candidate = CodeCandidate(
                code_system=getattr(cat, "code_system", "ICD-10-CM"),
                code_system_version=getattr(cat, "edition", None),
                code=code_str,
                billable=code_entry.get("billable"),
                title=cand["title"],
                rank=rank,
                confidence=conf,
                evidence_spans=diagnosis.evidence,
                rationale=f"Matched documented mention '{doc_text}' via {cand['match_type']}.",
                rule_flags=code_entry.get("rule_flags", []),
                clinician_query=spec_query,
                status=status
            )
            candidates.append(candidate)

        return candidates

    def _search(self, cat, text: str) -> List[Dict[str, Any]]:
        """Search the literal text and its abbreviation-expanded form; best score per code wins.

        With ICD_EMBEDDINGS_ENABLED and an index built for this edition, the exact / BM25 / fuzzy /
        embedding rankings are fused (RRF, exact matches pinned; docs/adr/0002). Otherwise - flag
        off, index missing, stub catalog - this is the unchanged lexical path."""
        variants = [text]
        expanded = expand_condition_abbreviations(text)
        if expanded.lower() != text.lower():
            variants.append(expanded)
        if settings.ICD_EMBEDDINGS_ENABLED and hasattr(cat, "search_channels"):
            from src.coding.hybrid import get_embedding_retriever
            emb = get_embedding_retriever()
            if emb.available(cat):
                return self._fused_search(cat, variants, emb)
        best: Dict[str, Dict[str, Any]] = {}
        for v in variants:
            for c in cat.search_candidates(v, top_k=max(10, settings.ICD_MAX_CANDIDATES * 2)):
                if c["code"] not in best or c["score"] > best[c["code"]]["score"]:
                    best[c["code"]] = c
        return sorted(best.values(), key=lambda c: c["score"], reverse=True)

    FUSED_PER_CHANNEL = 20

    def _fused_search(self, cat, variants: List[str], emb) -> List[Dict[str, Any]]:
        from src.coding.hybrid import fuse
        rankings: List[List[str]] = []
        lexical: Dict[str, tuple] = {}
        embedding: Dict[str, float] = {}
        for v in variants:
            channels = cat.search_channels(v)
            for name in ("exact", "bm25", "fuzzy"):
                ch = channels[name]
                if ch:
                    rankings.append(cat.rank_channel(ch, top_k=self.FUSED_PER_CHANNEL))
                for code, (score, mt) in ch.items():
                    if code not in lexical or score > lexical[code][0]:
                        lexical[code] = (score, mt)
            hits = emb.search(cat, v, top_k=self.FUSED_PER_CHANNEL)
            if hits:
                rankings.append([c for c, _ in hits])
            for code, cos in hits:
                embedding[code] = max(cos, embedding.get(code, -1.0))
        # only codes that are present in the edition (lexical channels may offer note scopes)
        lexical = {c: s for c, s in lexical.items() if cat._row(c) is not None}
        noise_floor, positive_median = emb.thresholds(cat)
        out = []
        for code, score, mt in fuse(rankings, lexical, embedding, noise_floor, positive_median):
            row = cat._row(code)
            if row is None:
                continue
            out.append({"code": row["code"], "title": row["title"], "score": score, "match_type": mt,
                        "billable": bool(row["billable"]), "code_system": cat.code_system, "edition": cat.edition})
            if len(out) >= self.FUSED_PER_CHANNEL:
                break
        return out

    def infer_from_medications(self, medications: List[NormalizedMedication], existing_diagnoses: List[CodedDiagnosis], catalog=None) -> List[CodedDiagnosis]:
        """
        FR-601 & BR-015: If an essential chronic medication is prescribed without any corresponding
        documented diagnosis (e.g. Metformin with no diabetes mentioned), suggest the diagnosis
        strictly labeled as 'suggested_not_documented' requiring clinician confirmation.
        """
        inferred: List[CodedDiagnosis] = []
        # Any documented mention (including negated) suppresses inference: we never
        # suggest a diagnosis that contradicts the documentation.
        existing_texts = [d.documented_text for d in existing_diagnoses]

        def documented(terms) -> bool:
            return any(has_any_term(t, terms) for t in existing_texts)

        cat = catalog if catalog is not None else self.catalog
        edition = getattr(cat, "edition", None)
        system = getattr(cat, "code_system", "ICD-10-CM")

        for med in medications:
            if drug_matches(med.generic_name, "Metformin") and cat.has_code("E11.9") and not documented(DIABETES_INFERENCE_TERMS):
                # Metformin suggests Type 2 Diabetes Mellitus
                cand = CodeCandidate(
                    code_system=system,
                    code_system_version=edition,
                    code="E11.9",
                    title="Type 2 diabetes mellitus without complications",
                    rank=1,
                    confidence=0.75,
                    rationale=f"Inferred from prescribed medication '{med.generic_name}' without documented diagnosis.",
                    status=CodingStatus.SUGGESTED_NOT_DOCUMENTED
                )
                inferred.append(CodedDiagnosis(
                    documented_text="[Suggested - Not Documented] Type 2 diabetes mellitus",
                    assertion=AssertionType.POSSIBLE,
                    codes=[cand],
                    status=CodingStatus.SUGGESTED_NOT_DOCUMENTED,
                    rule_flags=["suggested_from_medication"]
                ))
            elif drug_matches(med.generic_name, "Levothyroxine") and cat.has_code("E03.9") and not documented(THYROID_INFERENCE_TERMS):
                cand = CodeCandidate(
                    code_system=system,
                    code_system_version=edition,
                    code="E03.9",
                    title="Hypothyroidism, unspecified",
                    rank=1,
                    confidence=0.75,
                    rationale=f"Inferred from prescribed thyroid hormone '{med.generic_name}' without documented diagnosis.",
                    status=CodingStatus.SUGGESTED_NOT_DOCUMENTED
                )
                inferred.append(CodedDiagnosis(
                    documented_text="[Suggested - Not Documented] Hypothyroidism",
                    assertion=AssertionType.POSSIBLE,
                    codes=[cand],
                    status=CodingStatus.SUGGESTED_NOT_DOCUMENTED,
                    rule_flags=["suggested_from_medication"]
                ))

        return inferred
