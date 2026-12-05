"""C2 hybrid retrieval + constrained selector, C3 combination/sequencing, C5 calibration, C6 queries."""
import json

import pytest

from src.config import settings
from src.schemas.canonical import AssertionType, CodedDiagnosis, CodeCandidate, EvidenceSpan

STORE = settings.TERMINOLOGY_BACKEND != "stub" and (settings.BUILD_DIR / "manifest.json").exists()
store = pytest.mark.skipif(not STORE, reason="needs built ICD store")


# ------------------------------------------------------------------ C2 retrieval
def test_rrf_fusion():
    from src.coding.hybrid import rrf_fuse
    fused = rrf_fuse([["A", "B", "C"], ["B", "D"]], k=60)
    assert fused[0] == "B" and set(fused) == {"A", "B", "C", "D"}


@store
@pytest.mark.parametrize("typo,code", [("pnuemonia", "J18.9"), ("diabetis mellitus type 2", "E11.9"),
                                       ("hypertenshun", "I10")])
def test_fuzzy_channel_recovers_misspellings(typo, code):
    from src.coding.retriever import ICDRetriever
    d = CodedDiagnosis(documented_text=typo, assertion=AssertionType.PRESENT)
    cands = ICDRetriever().retrieve_for_diagnosis(d)
    assert code in [c.code for c in cands[:3]], [(c.code, c.confidence) for c in cands]


def test_embedding_retriever_reports_unavailable():
    from src.coding.hybrid import EmbeddingRetriever
    er = EmbeddingRetriever()
    assert er.available() in (True, False)
    if not er.available():
        assert "not installed" in er.status() or "not configured" in er.status()


# ------------------------------------------------------------------ C2 selector
def _cands():
    return [CodeCandidate(code="J18.9", title="Pneumonia, unspecified organism", confidence=0.9),
            CodeCandidate(code="J15.9", title="Unspecified bacterial pneumonia", confidence=0.8)]


def _diag():
    return CodedDiagnosis(documented_text="bacterial pneumonia", assertion=AssertionType.PRESENT,
                          evidence=[EvidenceSpan(start=0, end=19, text="bacterial pneumonia")])


def _select(monkeypatch, replies):
    from src.coding.selector import CandidateSelector
    from src.llm import provider as P
    fake = P.FakeProvider(replies)
    monkeypatch.setattr(P, "get_provider", lambda: fake)
    monkeypatch.setattr(settings, "LLM_CODE_SELECTOR", True)
    d = _diag()
    d.codes = _cands()
    CandidateSelector().apply(d, "Assessment: bacterial pneumonia, right lower lobe.")
    return d, fake


def test_selector_majority_vote_and_self_consistency(monkeypatch):
    ok = json.dumps({"code": "J15.9", "rationale": "bacterial documented", "evidence_span": "bacterial pneumonia"})
    other = json.dumps({"code": "J18.9", "rationale": "x", "evidence_span": "bacterial pneumonia"})
    monkeypatch.setattr(settings, "LLM_SELF_CONSISTENCY_N", 5)     # 3 of 5 votes -> 0.6
    d, fake = _select(monkeypatch, [ok, ok, ok, other, other])
    assert d.codes[0].code == "J15.9"
    assert d.codes[0].confidence_features["self_consistency"] == pytest.approx(0.6)
    # temperature > 0 so the n samples can disagree (user decision 2026-12-05, ADR 0004)
    assert fake.calls[0]["n"] == settings.LLM_SELF_CONSISTENCY_N and fake.calls[0]["temperature"] == settings.LLM_SELECTOR_TEMPERATURE


def test_selector_rejects_codes_outside_candidate_set(monkeypatch):
    bad = json.dumps({"code": "A41.9", "rationale": "sepsis", "evidence_span": "bacterial pneumonia"})
    d, _ = _select(monkeypatch, [bad])
    assert d.codes[0].code == "J18.9"  # deterministic order kept
    assert "llm_selection_rejected" in d.rule_flags


def test_selector_rejects_evidence_not_in_text(monkeypatch):
    bad = json.dumps({"code": "J15.9", "rationale": "x", "evidence_span": "sputum culture grew klebsiella"})
    d, _ = _select(monkeypatch, [bad])
    assert d.codes[0].code == "J18.9" and "llm_selection_rejected" in d.rule_flags


def test_selector_disabled_by_default():
    from src.coding.selector import CandidateSelector
    d = _diag()
    d.codes = _cands()
    CandidateSelector().apply(d, "x")
    assert d.codes[0].code == "J18.9" and not d.rule_flags


# ------------------------------------------------------------------ C3 combination + sequencing
def _run(text):
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    return ClinicalPipelineOrchestrator().process_document("Allergies: NKDA\n" + text, date_of_service="2026-11-24")


def _top(r, needle):
    d = next(d for d in r.diagnoses if needle.lower() in d.documented_text.lower())
    return d, (d.codes[0].code if d.codes else None)


def test_dm_with_ckd_single_line_gets_combination_and_additional_stage():
    r = _run("Diagnosis:\nType 2 diabetes mellitus with CKD stage 3\nRx:\nTab Amlodipine 5mg OD")
    d, top = _top(r, "diabetes")
    assert top == "E11.22" and "Combination Code" in d.codes[0].rationale
    assert [c.code for c in d.additional_codes] == ["N18.30"]
    assert not any(f.startswith("USE_ADDITIONAL_CODE") and "N18" in f for f in d.rule_flags)


@store
@pytest.mark.parametrize("ckd,expected", [("CKD stage 3", "I12.9"), ("CKD stage 5", "I12.0"), ("ESRD", "I12.0")])
def test_htn_ckd_code_chosen_by_stage_from_use_additional_notes(ckd, expected):
    r = _run(f"Diagnosis:\nHypertension\n{ckd}\nRx:\nTab Amlodipine 5mg OD")
    assert _top(r, "hypertension")[1] == expected


@store
def test_htn_with_heart_failure_and_ckd():
    assert _top(_run("Diagnosis:\nHypertension\nHeart failure\nRx:\nTab Amlodipine 5mg OD"), "hypertension")[1] == "I11.0"
    assert _top(_run("Diagnosis:\nHypertension\nHeart failure\nCKD stage 3\nRx:\nTab Amlodipine 5mg OD"),
                "hypertension")[1] == "I13.0"


@store
def test_type1_dm_ckd_uses_type1_combination():
    assert _top(_run("Diagnosis:\nT1DM\nCKD stage 3\nRx:\nTab Amlodipine 5mg OD"), "t1dm")[1] == "E10.22"


def test_manifestation_never_principal_and_sequenced_after_etiology():
    r = _run("Diagnosis:\nCKD stage 3\nType 2 diabetes mellitus\nRx:\nTab Amlodipine 5mg OD")
    ckd, _ = _top(r, "ckd")
    dm, dm_code = _top(r, "diabetes")
    assert dm_code == "E11.22" and dm.is_primary and not ckd.is_primary
    assert dm.sequence < ckd.sequence


@store
def test_symptom_not_principal_when_definitive_diagnosis_exists():
    r = _run("Diagnosis:\nFever\nPneumonia\nRx:\nTab Amlodipine 5mg OD")
    fever, _ = _top(r, "fever")
    pna, _ = _top(r, "pneumonia")
    assert pna.is_primary and not fever.is_primary


def test_combination_rules_cite_guidelines_and_unknown_codes_rejected(tmp_path):
    from src.coding.combination import CombinationEngine
    rules = json.loads((settings.DATA_DIR / "coding" / "combination_rules.json").read_text(encoding="utf-8"))
    assert all(r.get("guideline") and r.get("candidates") for r in rules["rules"])
    bad = {"rules": [{"id": "X", "guideline": "test", "priority": 1, "assign_to": "a",
                      "requires": [{"role": "a", "prefixes": ["I10"]}, {"role": "b", "prefixes": ["N18"]}],
                      "candidates": ["Z99.999"]}]}
    p = tmp_path / "r.json"
    p.write_text(json.dumps(bad))
    from src.terminology.loader import get_icd_catalog
    eng = CombinationEngine(p)
    assert eng.valid_candidates(eng.rules[0], get_icd_catalog().current) == []


@store
def test_z_code_use_additional_notes_are_advisory():
    r = _run("Diagnosis:\nType 2 diabetes mellitus with CKD stage 3\nRx:\nTab Amlodipine 5mg OD")
    d, _ = _top(r, "diabetes")
    z_flags = [f for f in d.rule_flags if "Z79" in f]
    assert z_flags and all(f.startswith("ADVISORY_") for f in z_flags)
    assert not any("ADVISORY" in x for x in r.routing_reasons)


# ------------------------------------------------------------------ C6 queries + crosswalk
import re as _re

_CODE_RE = _re.compile(r"\b[A-TV-Z][0-9][0-9A-Z](?:\.[0-9A-Z]{1,4})?\b")


def _query(r, needle):
    d = next(d for d in r.diagnoses if needle.lower() in d.documented_text.lower())
    return d.query


def _assert_non_leading(q):
    assert q and "Clinically undetermined" in q["options"] and any(o.startswith("Other") for o in q["options"])
    assert not _CODE_RE.search(q["question"]), "query must not name a code"
    assert not _re.search(r"(?i)reimburse|payment|DRG|revenue|denial", q["question"])
    assert "AHIMA" in q["compliance"]


@store
@pytest.mark.parametrize("text,gap", [("Diabetes", "diabetes_type"), ("CKD", "ckd_stage"),
                                      ("Pneumonia", "unspecified_with_specific_alternatives")])
def test_query_generated_only_for_documentation_gap(text, gap):
    r = _run(f"Diagnosis:\n{text}\nRx:\nTab Amlodipine 5mg OD")
    q = _query(r, text)
    assert q["gap_type"] == gap
    _assert_non_leading(q)
    assert q["question"] in r.clinician_queries


@store
@pytest.mark.parametrize("text", ["Type 2 diabetes mellitus with CKD stage 3", "Essential hypertension"])
def test_no_query_when_documentation_is_specific(text):
    r = _run(f"Diagnosis:\n{text}\nRx:\nTab Amlodipine 5mg OD")
    assert _query(r, text.split()[0]) is None


@store
def test_ckd_stage_query_options_come_from_code_set():
    q = _query(_run("Diagnosis:\nCKD\nRx:\nTab Amlodipine 5mg OD"), "ckd")
    assert any("stage 3" in o.lower() for o in q["options"])


def test_icd11_crosswalk_is_marked_approximate_for_icd10cm():
    from src.terminology.crosswalk import Crosswalk
    cw = Crosswalk()
    if not cw.available():
        pytest.skip("ICD-11 map not built")
    m = cw.to_icd11("E11.22", "ICD-10-CM")
    assert m["icd11_code"].startswith("5A11") and m["approximate"] and m["requires_review"]


def test_snomed_crosswalk_from_overlay_only():
    from src.terminology.crosswalk import Crosswalk
    from src.terminology.loader import get_icd_catalog
    m = Crosswalk.to_snomed(get_icd_catalog().current, "E11.9")
    assert m is None or (m["snomed_ct"] and m["requires_review"])
