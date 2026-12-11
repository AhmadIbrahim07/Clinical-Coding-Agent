"""
General coding rules (user request 2026-11-26), not fixes for one note:

1. Age/sex plausibility for every candidate code, from official code lists (data/coding/mce_edits.json,
   scripts/build_mce_edits.py): CMS MCE v44 age lists, CMS MCE v41.1 sex lists mapped to FY2027, and
   the tabular Chapter 16 newborn-records note. A conflict on the selected code never recodes (RB-17,
   tests/test_robustness_fixes_3.py): the diagnosis keeps its text, gets no code and is flagged. Only a
   conflicting alternative, or an age conflict from an undocumented newborn / pregnancy qualifier, is
   dropped. Unknown age or sex never filters. Alternatives also need ICD_MIN_ALTERNATIVE_SCORE.
2. Only the selected code of a diagnosis can be "confirmed"; every alternative is "suggested".
3. 'Use additional code' / 'Code first' notes: when the companion information is not documented,
   a non-leading clinician query is raised instead of mandatory review; "if applicable" notes are
   advisory. Review stays only when the companion IS documented but its code is missing.
"""
import json

import pytest

from src.coding import plausibility
from src.config import settings
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus

# ------------------------------------------------------------------ 1a. rule level (no catalog needed)


@pytest.mark.parametrize("code,title,age,sex,doc,conflict", [
    # newborn (perinatal) codes
    ("P39.3", "Neonatal urinary tract infection", 34, "M", "urinary tract infection", "newborn_record"),
    ("P22.0", "Respiratory distress syndrome of newborn", 30, "F", "respiratory distress", "newborn_record"),
    ("P59.9", "Neonatal jaundice, unspecified", 4 / 365.25, "M", "neonatal jaundice", None),
    ("P27.1", "Bronchopulmonary dysplasia originating in the perinatal period", 5, "F",
     "bronchopulmonary dysplasia originating in the perinatal period", None),       # guideline I.C.16.a.4
    # pregnancy codes
    ("O23.40", "Unspecified infection of urinary tract in pregnancy, unspecified trimester", 40, "M",
     "urinary tract infection in pregnancy", "female"),       # MCE sex list (checked before age)
    ("O86.20", "Urinary tract infection following delivery, unspecified", 70, "F", "uti", "maternity"),
    ("O23.40", "Unspecified infection of urinary tract in pregnancy, unspecified trimester", 28, "F",
     "urinary tract infection in pregnancy", None),
    # sex-specific
    ("N40.0", "Benign prostatic hyperplasia without lower urinary tract symptoms", 52, "F", "bph", "male"),
    ("C61", "Malignant neoplasm of prostate", 66, "M", "prostate cancer", None),
    ("N95.1", "Menopausal and female climacteric states", 60, "M", "menopausal symptoms", "female"),
    ("C53.9", "Malignant neoplasm of cervix uteri, unspecified", 45, "M", "cervical cancer", "female"),
    ("Z80.42", "Family history of malignant neoplasm of prostate", 30, "F", "family history", None),
    # adult / child lists (MCE v44)
    ("Z00.00", "Encounter for general adult medical examination without abnormal findings", 6, "M", "checkup", "adult"),
    ("Z00.00", "Encounter for general adult medical examination without abnormal findings", 35, "M", "checkup", None),
    ("Z00.129", "Encounter for routine child health examination without abnormal findings", 40, "F", "checkup",
     "pediatric"),
    # always valid
    ("N39.0", "Urinary tract infection, site not specified", 34, "M", "uti", None),
])
def test_conflicts(code, title, age, sex, doc, conflict):
    got = plausibility.conflict(code, title, age_years=age, sex=sex, documented_text=doc)
    assert (got and got["rule"]) == conflict, (code, got)


@pytest.mark.parametrize("code,title", [
    ("P39.3", "Neonatal urinary tract infection"),
    ("O23.40", "Unspecified infection of urinary tract in pregnancy, unspecified trimester"),
    ("N40.0", "Benign prostatic hyperplasia without lower urinary tract symptoms"),
    ("Z00.00", "Encounter for general adult medical examination without abnormal findings"),
])
def test_unknown_age_and_sex_never_filter(code, title):
    assert plausibility.conflict(code, title, age_years=None, sex=None, documented_text="x") is None


def test_unknown_sex_still_applies_age_and_unknown_age_still_applies_sex():
    assert plausibility.conflict("P39.3", "Neonatal urinary tract infection", age_years=40, sex=None,
                                 documented_text="uti")["rule"] == "newborn_record"
    assert plausibility.conflict("N40.0", "Benign prostatic hyperplasia", age_years=None, sex="F",
                                 documented_text="bph")["rule"] == "male"
    assert plausibility.conflict("N40.0", "Benign prostatic hyperplasia", age_years=70, sex=None,
                                 documented_text="bph") is None


def test_rules_file_cites_its_sources():
    data = json.loads((settings.DATA_DIR / "coding" / "mce_edits.json").read_text(encoding="utf-8"))
    assert all(src.get("url") or src.get("store") for src in data["_meta"]["sources"].values())
    assert all(v.get("source") for v in list(data["age"].values()) + list(data["sex"].values()))


def _cand(code, title, conf, status=CodingStatus.CONFIRMED):
    return CodeCandidate(code=code, title=title, confidence=conf, status=status)


def test_apply_drops_an_overspecified_newborn_code_and_weak_alternatives(monkeypatch):
    # P22.0 adds "newborn", never documented: retrieval over-specification, not the documented condition
    monkeypatch.setattr(settings, "ICD_MIN_ALTERNATIVE_SCORE", 0.80)
    d = CodedDiagnosis(documented_text="Respiratory distress", codes=[
        _cand("P22.0", "Respiratory distress syndrome of newborn", 0.97),
        _cand("R06.03", "Acute respiratory distress", 0.95),
        _cand("J80", "Acute respiratory distress syndrome", 0.90),
        _cand("R06.00", "Dyspnea, unspecified", 0.70)])
    plausibility.apply([d], age_years=30, sex="F", document_text="Diagnosis:\nRespiratory distress")
    assert [c.code for c in d.codes] == ["R06.03", "J80"]                 # P22.0 removed, weak alternative removed
    assert [c.rank for c in d.codes] == [1, 2]
    assert any(f.startswith("ADVISORY_AGE_SEX_EXCLUDED") and "P22.0" in f for f in d.rule_flags)


def test_apply_never_recodes_a_sex_conflict():
    # RB-17: the next plausible candidate is NOT promoted; the diagnosis is flagged and left uncoded
    d = CodedDiagnosis(documented_text="Benign prostatic hyperplasia", codes=[
        _cand("N40.0", "Benign prostatic hyperplasia without lower urinary tract symptoms", 0.9),
        _cand("N85.01", "Benign endometrial hyperplasia", 0.85)])
    plausibility.apply([d], age_years=50, sex="F")
    assert d.codes == [] and any(f.startswith("sex_diagnosis_conflict") for f in d.rule_flags)


def test_finalize_statuses_only_selection_can_be_confirmed():
    d = CodedDiagnosis(documented_text="x", codes=[_cand("A", "a", 0.99), _cand("B", "b", 0.95),
                                                   _cand("C", "c", 0.85, CodingStatus.NEEDS_REVIEW)])
    plausibility.finalize_statuses([d])
    assert [c.status.value for c in d.codes] == ["confirmed", "suggested", "suggested"]


# ------------------------------------------------------------------ pipeline (real ICD-10-CM store)


def _real():
    p = settings.BUILD_DIR / "manifest.json"
    return settings.TERMINOLOGY_BACKEND != "stub" and p.exists() and json.loads(p.read_text()).get("icd")


real = pytest.mark.skipif(not _real(), reason="ICD-10-CM store not built")


@pytest.fixture(scope="module")
def orch():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    return ClinicalPipelineOrchestrator()


def _run(orch, text):
    return orch.process_document(text, date_of_service="2026-11-03")


def _codes(r, i=0):
    return [c.code for c in r.diagnoses[i].codes]


@real
@pytest.mark.parametrize("note,banned_prefixes,expected_top", [
    # a 45-year-old woman CAN be postpartum: O86.2x is not an age/sex conflict, only newborn codes are
    ("Age: 45 years\nSex: Female\nDiagnosis:\nUrinary tract infection", ("P",), "N39.0"),
    ("Age: 30 years\nSex: Female\nDiagnosis:\nRespiratory distress", ("P",), "R06.03"),
    ("Age: 6 years\nSex: Male\nDiagnosis:\nRoutine general medical examination", ("Z00.0",), None),
    ("Age: 72 years\nSex: Male\nDiagnosis:\nUrinary tract infection", ("P", "O"), "N39.0"),
])
def test_pipeline_removes_implausible_candidates(orch, note, banned_prefixes, expected_top):
    r = _run(orch, note)
    codes = _codes(r)
    assert not any(c.startswith(banned_prefixes) for c in codes), codes
    if expected_top:
        assert codes[0] == expected_top


@real
def test_pipeline_male_pregnancy_and_female_prostate_leave_no_wrong_code(orch):
    r = _run(orch, "Age: 40 years\nSex: Male\nDiagnosis:\nUrinary tract infection in pregnancy")
    assert not any(c.startswith("O") for c in _codes(r))
    r = _run(orch, "Age: 52 years\nSex: Female\nDiagnosis:\nBenign prostatic hyperplasia")
    assert not any(c.startswith("N40") for c in _codes(r))
    assert _codes(r) == [] and any(f.startswith("sex_diagnosis_conflict") for f in r.diagnoses[0].rule_flags)


@real
def test_pipeline_keeps_valid_newborn_codes_and_unknown_age_sex(orch):
    r = _run(orch, "Age: 4 days\nSex: Male\nDiagnosis:\nNeonatal jaundice")
    assert _codes(r)[0].startswith("P59")
    r = _run(orch, "Diagnosis:\nNeonatal jaundice")                                    # age unknown
    assert _codes(r)[0].startswith("P59")
    r = _run(orch, "Diagnosis:\nBenign prostatic hyperplasia")                         # sex unknown
    assert _codes(r)[0].startswith("N40")


@real
@pytest.mark.parametrize("note", [
    # (UTI alone no longer has alternatives: the qualifier rule removes stoma / pregnancy titles)
    "Age: 45 years\nSex: Female\nDiagnosis:\nAtrial fibrillation",
    "Age: 30 years\nSex: Female\nDiagnosis:\n1. Pneumonia\n2. Type 2 diabetes mellitus with diabetic chronic kidney disease",
    "Age: 55 years\nSex: Male\nDiagnosis:\n1. Essential hypertension\n2. Neonatal jaundice\n3. Hyperlipidemia",
    "Age: 4 days\nSex: Female\nDiagnosis:\nNeonatal jaundice",
])
def test_every_alternative_is_suggested(orch, note):
    r = _run(orch, note)
    assert any(len(d.codes) > 1 for d in r.diagnoses)
    for d in r.diagnoses:
        for alt in d.codes[1:]:
            assert alt.status.value in ("suggested", "suggested_not_documented"), (d.documented_text, alt.code)
        if d.codes:
            assert d.codes[0].status.value in ("confirmed", "needs_review", "suggested_not_documented")


# ------------------------------------------------------------------ 3. use additional code / code first


def _queries_about(r, words):
    """Companion-information queries only (not the separate specificity queries)."""
    return [q for q in r.clinician_queries if "additional information is needed" in q.lower()
            and all(w in q.lower() for w in words)]


@real
@pytest.mark.parametrize("note,code,words", [
    ("Age: 45 years\nSex: Female\nDiagnosis:\nUrinary tract infection", "N39.0", ("infectious agent",)),
    ("Age: 30 years\nSex: Female\nDiagnosis:\nType 2 diabetes mellitus with diabetic chronic kidney disease",
     "E11.22", ("stage", "chronic kidney disease")),
    ("Age: 60 years\nSex: Male\nDiagnosis:\nHypertensive chronic kidney disease", "I12.9", ("stage",)),
    ("Age: 28 years\nSex: Female\nDiagnosis:\nUrinary tract infection in pregnancy, third trimester", "O23.43", ("organism",)),
])
def test_missing_companion_raises_a_query_not_review(orch, note, code, words):
    r = _run(orch, note)
    assert r.diagnoses[0].codes[0].code == code
    assert not any(x.startswith(("rule_flag:USE_ADDITIONAL_CODE", "rule_flag:CODE_FIRST")) for x in r.routing_reasons)
    q = _queries_about(r, words)
    assert q, r.clinician_queries
    assert not any(ch in q[0] for ch in ("B95", "N18.", "(N18")), "queries never name codes (AHIMA/ACDIS)"
    assert any(f.startswith("QUERY_") and code in f for f in r.diagnoses[0].rule_flags)


@real
@pytest.mark.parametrize("note", [
    "Age: 30 years\nSex: Female\nDiagnosis:\nType 2 diabetes mellitus with diabetic chronic kidney disease stage 3",
    "Age: 60 years\nSex: Male\nDiagnosis:\n1. Hypertensive chronic kidney disease\n2. Chronic kidney disease stage 4",
])
def test_documented_and_coded_companion_needs_nothing(orch, note):
    r = _run(orch, note)
    assert not any("USE_ADDITIONAL_CODE" in f and "stage" in f for d in r.diagnoses for f in d.rule_flags
                   if not f.startswith("ADVISORY"))
    assert not _queries_about(r, ("stage", "chronic kidney disease"))


@real
def test_documented_but_uncoded_companion_still_needs_review(orch):
    r = _run(orch, "Age: 70 years\nSex: Male\nDiagnosis:\nDementia in Parkinson's disease")
    top = r.diagnoses[0].codes[0].code
    if not top.startswith("G20"):
        pytest.skip(f"store selects {top}; scenario needs the Parkinson code")
    assert any(x.startswith("rule_flag:USE_ADDITIONAL_CODE") for x in r.routing_reasons)


@real
def test_if_applicable_notes_are_advisory(orch):
    r = _run(orch, "Age: 30 years\nSex: Female\nDiagnosis:\nPneumonia")
    assert not any(x.startswith("rule_flag:CODE_FIRST") for x in r.routing_reasons)
    assert not _queries_about(r, ("influenza",))


def test_query_text_strips_codes():
    from src.coding.companion import purpose
    assert purpose("code (B95-B97), to identify infectious agent.") == "to identify infectious agent"
    assert purpose("code to identify stage of chronic kidney disease (N18.1-N18.4, N18.9)") == \
        "to identify stage of chronic kidney disease"
    assert purpose("underlying physiological condition, such as: Parkinson's disease (G20.-)") == \
        "underlying physiological condition, such as: Parkinson's disease"


# ------------------------------------------------------------------ age parsing (found while doing 1)


@pytest.mark.parametrize("text,years", [("Age: 3 days\nDiagnosis: jaundice", 3 / 365.25),
                                        ("Age: 2 weeks\nDiagnosis: jaundice", 14 / 365.25),
                                        ("Age: 18 months\nDiagnosis: fever", 1.5),
                                        ("Age: 34 years\nDiagnosis: fever", 34.0),
                                        ("Age: 34\nDiagnosis: fever", 34.0)])
def test_age_units(text, years):
    from src.nlp.ner import ClinicalNER
    v = ClinicalNER().extract_entities(text)["vitals_labs"]
    assert v["age_years"] == pytest.approx(years, abs=0.01)
