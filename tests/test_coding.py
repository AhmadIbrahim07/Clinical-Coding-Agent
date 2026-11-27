"""
Unit Tests for ICD-10 Candidate Retrieval, Combination Codes, and Rule Engine
"""

from src.schemas.canonical import CodedDiagnosis, AssertionType
from src.coding.retriever import ICDRetriever
from src.coding.reranker import ICDReranker
from src.coding.rule_engine import ICDRuleEngine


def test_icd_candidate_retrieval():
    retriever = ICDRetriever()
    diag = CodedDiagnosis(documented_text="Type 2 diabetes mellitus without complications", assertion=AssertionType.PRESENT)
    candidates = retriever.retrieve_for_diagnosis(diag)

    assert len(candidates) > 0
    top = candidates[0]
    assert top.code == "E11.9"
    assert top.confidence >= 0.90


def test_icd_negation_abstention():
    retriever = ICDRetriever()
    # Ruled out condition must NOT receive any active codes (BRU-2)
    diag = CodedDiagnosis(documented_text="Tuberculosis", assertion=AssertionType.ABSENT)
    candidates = retriever.retrieve_for_diagnosis(diag)

    assert len(candidates) == 0


def test_icd_combination_code_resolution():
    retriever = ICDRetriever()
    reranker = ICDReranker()

    diag1 = CodedDiagnosis(documented_text="Type 2 diabetes mellitus", assertion=AssertionType.PRESENT)
    diag2 = CodedDiagnosis(documented_text="CKD stage 3", assertion=AssertionType.PRESENT)

    diag1.codes = retriever.retrieve_for_diagnosis(diag1)
    diag2.codes = retriever.retrieve_for_diagnosis(diag2)

    resolved = reranker.rerank_and_resolve_combinations([diag1, diag2])

    # diag1 should now have E11.22 (T2DM with CKD) as rank 1 combination code
    top_code = resolved[0].codes[0]
    assert top_code.code == "E11.22"
    assert "Combination Code" in top_code.rationale


def test_rule_engine_excludes1_and_queries():
    rule_engine = ICDRuleEngine()
    retriever = ICDRetriever()

    # Generic "Osteoarthritis" triggers specificity query recommendation
    diag = CodedDiagnosis(documented_text="Osteoarthritis", assertion=AssertionType.PRESENT)
    diag.codes = retriever.retrieve_for_diagnosis(diag)

    validated_diags, queries = rule_engine.validate_diagnoses([diag])
    assert len(queries) > 0
    assert any("joint site" in q.lower() or "laterality" in q.lower() for q in queries)


if __name__ == "__main__":
    test_icd_candidate_retrieval()
    test_icd_negation_abstention()
    test_icd_combination_code_resolution()
    test_rule_engine_excludes1_and_queries()
    print("All ICD coding tests passed successfully!")
