"""robustness-fixes-3 (ADR 0006).

RB-17: an age/sex conflict never recodes. When the SELECTED code of a documented diagnosis conflicts with
the patient's recorded sex (CMS MCE sex lists) or age (CMS MCE v44 age lists, tabular Chapter 16), the
documented diagnosis is kept, no code is assigned, and a sex_diagnosis_conflict / age_diagnosis_conflict
flag with the evidence quote sends it to review. Sex not recorded for a sex-specific code: the code is kept,
flagged sex_not_recorded and never confirmed. Sex is never inferred. The only candidate dropped without
abstaining is an AGE conflict whose title adds a newborn / pregnancy qualifier the note never mentions
(retrieval over-specification, e.g. P22.0 for "respiratory distress" in an adult).

RB-5 / KG-005 (I8): one high-alert alert per drug per document, with merged classes and evidence; no two
alerts share (alert type, drug set).
"""
import itertools

import pytest

from src.coding import plausibility
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus, EvidenceSpan
from src.schemas.fhir import build_fhir_bundle
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM FY2027 store")
CONFLICT_FLAGS = ("sex_diagnosis_conflict", "age_diagnosis_conflict")


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def run(orch, text):
    return orch.process_document(text, document_id="t", date_of_service="2026-11-01")


def _c(code, title, conf=0.9):
    return CodeCandidate(code=code, title=title, confidence=conf, status=CodingStatus.CONFIRMED)


def _d(text, *cands, start=0):
    return CodedDiagnosis(documented_text=text, codes=list(cands),
                          evidence=[EvidenceSpan(start=start, end=start + len(text), text=text)])


def _flag(d, prefix):
    return next((f for f in d.rule_flags if f.startswith(prefix)), None)


def _all_codes(d):
    return [c.code for c in d.codes + d.additional_codes]


# ---------------------------------------------------------------- RB-17, rule level (no catalog needed)
BPH = [("N40.0", "Benign prostatic hyperplasia without lower urinary tract symptoms", 0.88),
       ("N40.1", "Benign prostatic hyperplasia with lower urinary tract symptoms", 0.87),
       ("N85.01", "Benign endometrial hyperplasia", 0.674)]
EH = [("N85.00", "Endometrial hyperplasia, unspecified", 0.95),
      ("N85.01", "Benign endometrial hyperplasia", 0.9),
      ("N40.0", "Benign prostatic hyperplasia without lower urinary tract symptoms", 0.7)]


def test_bph_in_a_female_is_flagged_not_recoded():
    d = _d("BPH", *[_c(*x) for x in BPH])
    plausibility.apply([d], age_years=70, sex="Female", sex_evidence="70 y F")
    assert d.codes == [] and d.additional_codes == []                   # no N85.01 or any other substitute
    f = _flag(d, "sex_diagnosis_conflict")
    assert f and '"BPH"' in f and "N40.0" in f and "male-only" in f and "Female" in f and "70 y F" in f, d.rule_flags
    assert d.status == CodingStatus.NEEDS_REVIEW
    assert d.query and d.query["gap_type"] == "sex_diagnosis_conflict" and "BPH" in d.query["question"]
    assert "no_code_plausible_for_age_sex" not in d.rule_flags


def test_conflict_flag_quotes_are_single_line():
    # dev corpus: "79\nF" (age line, sex on the next line) put a newline inside the flag
    d = _d("BPH", *[_c(*x) for x in BPH])
    plausibility.apply([d], age_years=79, sex="Female", sex_evidence="79\nF")
    f = _flag(d, "sex_diagnosis_conflict")
    assert "\n" not in f and '("79 F")' in f


def test_endometrial_hyperplasia_in_a_male_is_flagged_not_recoded():
    d = _d("Endometrial hyperplasia", *[_c(*x) for x in EH])
    plausibility.apply([d], age_years=55, sex="M")
    assert d.codes == [] and "N40.0" not in _all_codes(d)
    f = _flag(d, "sex_diagnosis_conflict")
    assert f and "N85.00" in f and "female-only" in f and "Male" in f


@pytest.mark.parametrize("text,code,title", [
    ("Pregnant, 20 weeks", "Z33.1", "Pregnant state, incidental"),
    ("Pregnant, 20 weeks", "Z3A.20", "20 weeks gestation of pregnancy"),
    ("Hyperemesis gravidarum", "O21.0", "Mild hyperemesis gravidarum"),
])
def test_pregnancy_code_in_a_male_is_flagged_not_recoded(text, code, title):
    d = _d(text, _c(code, title, 0.9), _c("R11.2", "Nausea with vomiting, unspecified", 0.85))
    plausibility.apply([d], age_years=30, sex="Male")
    assert d.codes == [], _all_codes(d)
    assert _flag(d, "sex_diagnosis_conflict")


def test_missing_sex_keeps_the_code_flags_it_and_never_confirms():
    d = _d("BPH", *[_c(*x) for x in BPH])
    plausibility.apply([d], age_years=70, sex=None)
    assert d.codes[0].code == "N40.0"
    assert _flag(d, "sex_not_recorded") and "N40.0" in _flag(d, "sex_not_recorded")
    assert not any(_flag(d, p) for p in CONFLICT_FLAGS)
    plausibility.finalize_statuses([d])
    assert all(c.status != CodingStatus.CONFIRMED for c in d.codes) and d.status != CodingStatus.CONFIRMED


def test_age_conflict_on_the_documented_condition_abstains():
    d = _d("Age-related cataract", _c("H25.9", "Unspecified age-related cataract", 0.95),
           _c("H26.9", "Unspecified cataract", 0.9))
    plausibility.apply([d], age_years=5, sex="F", document_text="Diagnosis:\nAge-related cataract")
    assert d.codes == []
    f = _flag(d, "age_diagnosis_conflict")
    assert f and "H25.9" in f and "5 years" in f and '"Age-related cataract"' in f


def test_newborn_code_in_an_adult_abstains_unless_a_perinatal_origin_is_documented():
    d = _d("Neonatal jaundice", _c("P59.9", "Neonatal jaundice, unspecified", 0.95))
    plausibility.apply([d], age_years=40, sex="M", document_text="Diagnosis:\nNeonatal jaundice")
    assert d.codes[0].code == "P59.9"                                    # Official Guidelines I.C.16.a.4
    d = _d("Hyperbilirubinemia", _c("P59.9", "Neonatal jaundice, unspecified", 0.95),
           _c("E80.7", "Disorder of bilirubin metabolism, unspecified", 0.8))
    plausibility.apply([d], age_years=40, sex="M", document_text="Diagnosis:\nHyperbilirubinemia")
    # the title adds "neonatal", never documented: over-specification, dropped; E80.7 codes the same text
    assert [c.code for c in d.codes] == ["E80.7"]
    assert _flag(d, "ADVISORY_AGE_SEX_EXCLUDED") and not any(_flag(d, p) for p in CONFLICT_FLAGS)


def test_undocumented_newborn_qualifier_on_the_selected_code_is_dropped_not_abstained():
    d = _d("Respiratory distress", _c("P22.0", "Respiratory distress syndrome of newborn", 0.97),
           _c("R06.03", "Acute respiratory distress", 0.95))
    plausibility.apply([d], age_years=30, sex="F", document_text="Diagnosis:\nRespiratory distress")
    assert [c.code for c in d.codes] == ["R06.03"]
    assert "P22.0" in _flag(d, "ADVISORY_AGE_SEX_EXCLUDED")


def test_undocumented_congenital_qualifier_on_a_newborn_code_is_dropped_not_abstained():
    # synthetic_v1 hard-00018 / hard-00187: "chickenpox" in an adult; P35.8 (congenital varicella) ranks first
    d = _d("chickenpox", _c("P35.8", "Other congenital viral diseases", 0.9),
           _c("B01.9", "Varicella without complication", 0.88))
    plausibility.apply([d], age_years=34, sex="F", document_text="Diagnosis:\nchickenpox")
    assert [c.code for c in d.codes] == ["B01.9"]
    assert "P35.8" in _flag(d, "ADVISORY_AGE_SEX_EXCLUDED") and not _flag(d, "age_diagnosis_conflict")
    d = _d("Congenital varicella", _c("P35.8", "Other congenital viral diseases", 0.9))
    plausibility.apply([d], age_years=34, sex="F", document_text="Diagnosis:\nCongenital varicella")
    assert d.codes[0].code == "P35.8"                                   # documented: I.C.16.a.4 keeps it


def test_a_conflicting_alternative_is_dropped_and_the_selection_is_unchanged():
    d = _d("Hyperplasia of prostate", _c("N40.0", BPH[0][1], 0.9), _c("N85.01", "Benign endometrial hyperplasia", 0.85))
    plausibility.apply([d], age_years=70, sex="M")
    assert [c.code for c in d.codes] == ["N40.0"]
    assert "N85.01" in _flag(d, "ADVISORY_AGE_SEX_EXCLUDED")
    assert not any(_flag(d, p) for p in CONFLICT_FLAGS)


SEX_SPECIFIC = [("C61", "Malignant neoplasm of prostate", "M"), ("N40.1", BPH[1][1], "M"),
                ("R97.20", "Elevated prostate specific antigen [PSA]", "M"), ("Z12.5", "Screening prostate", "M"),
                ("N85.00", EH[0][1], "F"), ("D25.9", "Leiomyoma of uterus, unspecified", "F"),
                ("C53.9", "Malignant neoplasm of cervix uteri, unspecified", "F"), ("Z33.1", "Pregnant state, incidental", "F"),
                ("O24.410", "Gestational diabetes mellitus in pregnancy, diet controlled", "F")]
NEUTRAL = [("N39.0", "Urinary tract infection, site not specified"), ("I10", "Essential (primary) hypertension"),
           ("R10.9", "Unspecified abdominal pain")]


@pytest.mark.parametrize("spec,sex,neutral", list(itertools.product(SEX_SPECIFIC, ("Female", "Male", None), NEUTRAL)))
def test_a_conflict_never_leaves_a_code_and_a_match_is_never_flagged(spec, sex, neutral):
    code, title, only = spec
    d = _d("x documented", _c(code, title, 0.95), _c(*neutral, 0.9))
    plausibility.apply([d], age_years=40, sex=sex)
    conflict = any(_flag(d, p) for p in CONFLICT_FLAGS)
    if sex is None:
        assert not conflict and d.codes[0].code == code and _flag(d, "sex_not_recorded")
    elif sex[0] == only:
        assert not conflict and d.codes[0].code == code and not _flag(d, "sex_not_recorded")
    else:
        assert conflict and d.codes == [] and d.additional_codes == []


def test_apply_twice_is_stable():
    d = _d("BPH", *[_c(*x) for x in BPH])
    plausibility.apply([d], age_years=70, sex="F")
    flags = list(d.rule_flags)
    plausibility.apply([d], age_years=70, sex="F")
    assert d.rule_flags == flags and d.codes == []


def test_edit_lists_are_built_from_cited_official_sources():
    data = plausibility._load()
    meta = data["_meta"]
    assert set(meta["sources"]) >= {"mce_v44", "mce_v41_1", "icd10cm_fy2024_apr"}
    assert all(len(s.get("sha256", "x" * 64)) == 64 for s in meta["sources"].values())
    assert set(data["age"]) == {"newborn", "pediatric", "maternity", "adult", "newborn_record"}
    assert not set(data["sex"]["F"]["codes"]) & set(data["sex"]["M"]["codes"])


# ---------------------------------------------------------------- RB-17, pipeline (real FY2027 store)
@store
def test_pipeline_bph_in_female(orch):
    res = run(orch, "Age: 70 years\nSex: Female\nDiagnosis:\nBPH\n")
    d = next(d for d in res.diagnoses if d.documented_text == "BPH")
    assert d.codes == [] and _flag(d, "sex_diagnosis_conflict") and d.status == CodingStatus.NEEDS_REVIEW
    assert "Sex: Female" in _flag(d, "sex_diagnosis_conflict")
    assert not any(c.startswith("N85") for x in res.diagnoses for c in _all_codes(x))
    bundle = build_fhir_bundle(res)
    codes = [c["code"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Condition"
             for c in e["resource"].get("code", {}).get("coding", [])]
    assert not any(c.startswith(("N85", "N40")) for c in codes), codes
    assert res.overall_status.value != "ready_for_quick_approval"


@store
def test_pipeline_endometrial_hyperplasia_in_male(orch):
    res = run(orch, "Age: 55 years\nSex: Male\nDiagnosis:\nEndometrial hyperplasia\n")
    d = res.diagnoses[0]
    assert d.codes == [] and _flag(d, "sex_diagnosis_conflict"), (_all_codes(d), d.rule_flags)


@store
def test_pipeline_pregnancy_in_male(orch):
    res = run(orch, "Age: 30 years\nSex: Male\nDiagnosis:\nPregnancy, 20 weeks\n")
    d = res.diagnoses[0]
    assert not any(c.startswith(("O", "Z33", "Z3A")) for c in _all_codes(d)), _all_codes(d)
    assert _flag(d, "sex_diagnosis_conflict"), d.rule_flags


@store
def test_pipeline_missing_sex_keeps_bph_flags_and_does_not_guess(orch):
    res = run(orch, "Age: 70 years\nDiagnosis:\nBenign prostatic hyperplasia\n")
    d = res.diagnoses[0]
    assert d.codes and d.codes[0].code.startswith("N40") and _flag(d, "sex_not_recorded")
    assert all(c.status != CodingStatus.CONFIRMED for c in d.codes)
    assert "gender" not in res.vitals_labs


# ---------------------------------------------------------------- RB-5 / KG-005
def _i8_keys(res):
    return [(frozenset(x.lower() for x in a.implicated_drugs), a.alert_type.value) for a in res.safety_alerts]


def test_tramadol_has_exactly_one_high_alert_alert_with_both_classes(orch):
    res = run(orch, "Allergies: NKDA\nDiagnosis: Pain\nRx:\nTab Tramadol 50mg TDS\n")
    ha = [a for a in res.safety_alerts if a.alert_type.value == "high_alert_medication"]
    assert len(ha) == 1, [a.title for a in ha]
    msg = ha[0].message.lower()
    assert "controlled" in msg and "ismp" in msg
    med = next(m for m in res.medications if m.generic_name.lower() == "tramadol")
    assert [a.alert_type.value for a in med.alerts].count("high_alert_medication") == 1


def test_one_high_alert_alert_per_drug_per_document_with_merged_evidence(orch):
    note = "Allergies: NKDA\nDiagnosis: Pain\nRx:\nTab Tramadol 50mg TDS\nTab Tramadol 50mg SOS\n"
    res = run(orch, note)
    ha = [a for a in res.safety_alerts if a.alert_type.value == "high_alert_medication"]
    assert len(ha) == 1, [a.title for a in ha]
    quotes = [e.text for e in ha[0].evidence]
    assert len(quotes) == 2 and all("Tramadol" in q for q in quotes), quotes
    assert len(_i8_keys(res)) == len(set(_i8_keys(res)))


def test_merging_keeps_severe_ddi_alerts(orch):
    res = run(orch, "Allergies: NKDA\nDiagnosis: Depression, pain\nRx:\nTab Sertraline 50mg OD\nTab Tramadol 50mg TDS\n")
    ddi = [a for a in res.safety_alerts if a.alert_type.value == "drug_drug_interaction"]
    assert ddi and max(a.severity.value in ("major", "contraindicated") for a in ddi)
    assert len(_i8_keys(res)) == len(set(_i8_keys(res)))


def test_merge_duplicate_alerts_keeps_the_highest_severity_and_unions_sources():
    from src.safety.merge import merge_duplicate_alerts
    from src.schemas.canonical import AlertSeverity, AlertType, SafetyAlert
    a = SafetyAlert(alert_type=AlertType.DDI, severity=AlertSeverity.MODERATE, title="t", message="m1",
                    implicated_drugs=["Warfarin", "Ibuprofen"], source_reference="S1", clinical_rationale="r")
    b = SafetyAlert(alert_type=AlertType.DDI, severity=AlertSeverity.MAJOR, title="t", message="m2",
                    implicated_drugs=["ibuprofen", "warfarin"], source_reference="S2", action_required=True, clinical_rationale="r")
    c = SafetyAlert(alert_type=AlertType.HIGH_ALERT, severity=AlertSeverity.MINOR, title="h", message="h",
                    implicated_drugs=["Warfarin"], source_reference="S3", clinical_rationale="r")
    out = merge_duplicate_alerts([a, b, c])
    assert len(out) == 2
    m = next(x for x in out if x.alert_type == AlertType.DDI)
    assert m.severity == AlertSeverity.MAJOR and m.action_required and "S1" in m.source_reference and "S2" in m.source_reference
