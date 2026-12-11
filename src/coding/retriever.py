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
from src.nlp.negated_qualifiers import negated_stems, title_asserts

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


_NON_PREFIX = re.compile(r"(?i)\bnon[-\s]+(?=[a-z]{3})")


def drop_negated_qualifiers(text: str, cands: List[Dict[str, Any]],
                            excluded: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """RB-21: drop candidates whose title asserts a qualifier the mention negates
    ("non-alcoholic fatty liver" never gets "Alcoholic fatty liver"). src/nlp/negated_qualifiers.py."""
    stems = negated_stems(text or "")
    if not stems:
        return cands
    kept = []
    for c in cands:
        hit = title_asserts(c.get("title", ""), stems)
        if hit:
            if excluded is not None:
                excluded.append(f"{c['code']} ({hit.lower()})")
        else:
            kept.append(c)
    return kept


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
        excluded: List[str] = []
        candidates_raw = self.candidate_pool(cat, doc_text, diagnosis, excluded=excluded)
        if excluded:                          # RB-21: never retrieved; listed so a coder can see why
            flag = "ADVISORY_NEGATED_QUALIFIER_EXCLUDED: " + "; ".join(dict.fromkeys(excluded))
            if flag not in diagnosis.rule_flags:
                diagnosis.rule_flags.append(flag)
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
                rationale=f"Matched documented mention '{doc_text}' via {cand['match_type']}"
                          + (f" (LLM rewrite '{cand['rewrite_term']}'; review required)" if cand.get("rewrite_term") else "")
                          + (f" (corroborated by LLM rewrite '{cand['corroborated_by']}'; review required)"
                             if cand.get("corroborated_by") else "")
                          + (f", reranked (cross-encoder {cand['rerank']:.3f})." if cand.get("rerank") is not None else "."),
                rule_flags=code_entry.get("rule_flags", []),
                clinician_query=spec_query,
                status=status,
                match_type=cand.get("match_type"),
            )
            candidate.confidence_features["lexical_score"] = float(cand["score"])   # selector pin; ignored by combine()
            if cand.get("corroborated_by"):
                candidate.confidence_features["llm_corroborated"] = 1.0   # keeps it review-only after calibration
            if cand.get("rerank") is not None:
                # C5 feature for later calibration; calibration.combine() does not use it yet
                candidate.confidence_features["rerank"] = round(float(cand["rerank"]), 4)
            candidates.append(candidate)

        return candidates

    def candidate_pool(self, cat, text: str, diagnosis: Optional[CodedDiagnosis] = None,
                       excluded: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """ranked_pool() plus, when LLM_QUERY_REWRITE is on and the gate allows it, codes found by
        retrieving LLM-proposed clinical terms for a weak mention (src/coding/llm_rewrite.py).
        Codes whose title asserts a qualifier the mention negates are never returned (RB-21)."""
        pool = self.ranked_pool(cat, text, excluded=excluded)
        if not settings.LLM_QUERY_REWRITE:
            return pool
        from src.coding import llm_rewrite as RW
        from src.llm.gate import llm_allowed
        if not llm_allowed() or not RW.needs_rewrite(pool):
            return pool
        terms, why = RW.rewrite_terms(text, cat)
        if why:
            if diagnosis is not None and why.startswith("llm_rewrite_rejected")                     and "llm_rewrite_rejected" not in diagnosis.rule_flags:
                diagnosis.rule_flags.append("llm_rewrite_rejected")
            return pool
        extra: Dict[str, Dict[str, Any]] = {}
        for t in terms:
            for c in self.ranked_pool(cat, t)[:settings.ICD_RERANKER_POOL]:
                if not RW.billable(cat, c["code"]):
                    continue                     # same rule as the embedding channel: billable codes only
                if c["code"] not in extra or c["score"] > extra[c["code"]]["score"]:
                    extra[c["code"]] = dict(c, rewrite_term=t)
        # Rewrite terms lose the "non-" prefix: filter against the original mention again.
        return drop_negated_qualifiers(text + " ; " + expand_condition_abbreviations(text), RW.merge(pool, extra),
                                       excluded)

    def ranked_pool(self, cat, text: str, excluded: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Candidates in final order, before the score cut-off.

        With ICD_RERANKER_ENABLED and the model available: a wider pool (lexical top-N plus embedding
        top-N when embeddings are on) reranked by the cross-encoder under fixed safety rules
        (src/coding/cross_encoder.py, docs/adr/0003). Otherwise exactly _search()."""
        if settings.ICD_RERANKER_ENABLED:
            from src.coding.cross_encoder import get_cross_encoder
            rr = get_cross_encoder()
            if rr.available():
                return rr.rerank(cat, text, self._search(cat, text, lexical_top_k=settings.ICD_RERANKER_POOL,
                                                         excluded=excluded))
        return self._search(cat, text, excluded=excluded)

    def _search(self, cat, text: str, lexical_top_k: Optional[int] = None,
                excluded: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Search the literal text and its abbreviation-expanded form; best score per code wins.

        With ICD_EMBEDDINGS_ENABLED and an index built for this edition, codes found ONLY by the
        embedding channel are appended after the unchanged lexical ranking (docs/adr/0002).
        Otherwise - flag off, index missing, stub catalog - only the lexical path runs."""
        variants = [text]
        expanded = expand_condition_abbreviations(text)
        if expanded.lower() != text.lower():
            variants.append(expanded)
        fused = _NON_PREFIX.sub("non", text)    # "non-alcoholic" -> "nonalcoholic", as the tabular writes it
        if fused.lower() != text.lower():
            variants.append(fused)
        lexical = self._lexical_search(cat, variants, lexical_top_k)
        if settings.ICD_EMBEDDINGS_ENABLED and hasattr(cat, "_row"):
            from src.coding.hybrid import get_embedding_retriever
            emb = get_embedding_retriever()
            if emb.available(cat):
                return drop_negated_qualifiers(" ; ".join(variants), self._with_embeddings(cat, variants, lexical, emb),
                                               excluded)
        return drop_negated_qualifiers(" ; ".join(variants), lexical, excluded)

    def _lexical_search(self, cat, variants: List[str], top_k: Optional[int] = None) -> List[Dict[str, Any]]:
        best: Dict[str, Dict[str, Any]] = {}
        k = top_k or max(10, settings.ICD_MAX_CANDIDATES * 2)
        for v in variants:
            for c in cat.search_candidates(v, top_k=k):
                if c["code"] not in best or c["score"] > best[c["code"]]["score"]:
                    best[c["code"]] = c
        return sorted(best.values(), key=lambda c: c["score"], reverse=True)

    EMBEDDING_TOP_K = 20

    def _with_embeddings(self, cat, variants: List[str], lexical: List[Dict[str, Any]], emb) -> List[Dict[str, Any]]:
        from src.coding.hybrid import append_embedding_only
        hits: Dict[str, tuple] = {}
        for v in variants:
            for code, cos, z in emb.search(cat, v, top_k=self.EMBEDDING_TOP_K):
                if code not in hits or cos > hits[code][0]:
                    hits[code] = (cos, z)
        out = append_embedding_only(lexical, hits, cat._row, limit=self.EMBEDDING_TOP_K)
        for c in out:
            c.setdefault("code_system", cat.code_system)
            c.setdefault("edition", cat.edition)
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
