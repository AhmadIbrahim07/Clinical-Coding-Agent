"""fixes-5 (ADR 0006).

RB-23 coma qualifier: a code whose title ADDS coma ("Nondiabetic hypoglycemic coma" E15, "... with coma")
is dropped unless the note documents coma (coma / comatose / unresponsive / unconscious). Unlike the other
entries of data/coding/alternative_qualifiers.json this one also applies to the SELECTED code (it is an
over-specification, not a plausible reading of the documented condition), so the next candidate stands.
A title that says "without coma" never adds coma. Expected codes from the FY2027 tabular and index:
  hypoglycemia NOS -> E16.2 (index Hypoglycemia (spontaneous)); "nondiabetic" is indexed only under
  Coma > hypoglycemic (nondiabetic) -> E15; diabetic hypoglycemia with coma -> E11.641 (Diabetes, with
  hypoglycemia, with coma; type unspecified defaults to type 2, Official Guidelines I.C.4.a.2).

RB-24 review-of-systems statements ("Review of systems otherwise unremarkable", "ROS negative") are
accounted as ROS lines, never diagnoses. A positive ROS finding stays a finding.
"""
import pytest

from src.coding import plausibility
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM FY2027 store")


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def run(orch, text):
    return orch.process_document(text, document_id="t", date_of_service="2026-11-01")


def _c(code, title, conf=0.9):
    return CodeCandidate(code=code, title=title, confidence=conf, status=CodingStatus.NEEDS_REVIEW)


def _diag(text, *cands):
    return CodedDiagnosis(documented_text=text, codes=list(cands))


# ---------------------------------------------------------------- RB-23 coma qualifier (unit)
def test_selected_code_adding_coma_is_dropped_when_coma_not_documented():
    d = _diag("Non-diabetic hypoglycemia", _c("E15", "Nondiabetic hypoglycemic coma", 0.95),
              _c("E16.2", "Hypoglycemia, unspecified", 0.9))
    plausibility.apply_qualifiers([d], "Diagnosis:\nNon-diabetic hypoglycemia")
    assert [c.code for c in d.codes] == ["E16.2"] and d.codes[0].rank == 1
    assert any(f.startswith("ADVISORY_QUALIFIER_NOT_DOCUMENTED") and "E15 (coma)" in f for f in d.rule_flags)


@pytest.mark.parametrize("doc", [
    "Diagnosis:\nHypoglycemic coma",
    "Found unresponsive at home\nDiagnosis:\nHypoglycemia",
    "Brought in unconscious\nDiagnosis:\nHypoglycemia",
    "Patient comatose on arrival\nDiagnosis:\nHypoglycemia",
])
def test_coma_documented_keeps_the_coma_code(doc):
    d = _diag("x", _c("E15", "Nondiabetic hypoglycemic coma", 0.95), _c("E16.2", "Hypoglycemia, unspecified"))
    plausibility.apply_qualifiers([d], doc)
    assert [c.code for c in d.codes] == ["E15", "E16.2"], doc


def test_title_saying_without_coma_does_not_add_coma():
    d = _diag("Hepatic failure", _c("K72.90", "Hepatic failure, unspecified without coma", 0.98),
              _c("K72.10", "Chronic hepatic failure without coma"), _c("K72.11", "Chronic hepatic failure with coma"))
    plausibility.apply_qualifiers([d], "Diagnosis:\nHepatic failure")
    assert [c.code for c in d.codes] == ["K72.90", "K72.10"]


def test_coma_word_matching_is_word_boundary_only():
    # "comatose" documents coma; "comacompound" / "glaucoma" must not.
    d = _diag("x", _c("E15", "Nondiabetic hypoglycemic coma", 0.95), _c("E16.2", "Hypoglycemia, unspecified"))
    plausibility.apply_qualifiers([d], "History: glaucoma\nDiagnosis:\nNon-diabetic hypoglycemia")
    assert [c.code for c in d.codes] == ["E16.2"]


def test_other_qualifiers_still_never_touch_the_selected_code():
    d = _diag("Hypothyroidism", _c("E89.0", "Postprocedural hypothyroidism", 0.95),
              _c("E03.9", "Hypothyroidism, unspecified", 0.9))
    plausibility.apply_qualifiers([d], "Diagnosis: Hypothyroidism")
    assert [c.code for c in d.codes] == ["E89.0", "E03.9"]


def test_only_coma_code_left_means_no_code_not_a_guess():
    d = _diag("Non-diabetic hypoglycemia", _c("E15", "Nondiabetic hypoglycemic coma", 0.95))
    plausibility.apply_qualifiers([d], "Diagnosis:\nNon-diabetic hypoglycemia")
    assert d.codes == []


# ---------------------------------------------------------------- RB-23 coma qualifier (pipeline)
@store
@pytest.mark.parametrize("mention", ["Non-diabetic hypoglycemia", "Nondiabetic hypoglycemia",
                                     "Non diabetic hypoglycemia"])
def test_non_diabetic_hypoglycemia_codes_e16_2(orch, mention):
    res = run(orch, f"Age: 45 years\nSex: Male\nDiagnosis:\n{mention}\n")
    codes = [c.code for c in res.diagnoses[0].codes]
    assert codes and codes[0] == "E16.2", codes
    assert "E15" not in codes


@store
def test_hypoglycemic_coma_documented_still_codes_e15(orch):
    res = run(orch, "Age: 45 years\nSex: Male\nDiagnosis:\nHypoglycemic coma\n")
    assert res.diagnoses[0].codes[0].code == "E15"


@store
@pytest.mark.parametrize("mention", ["Diabetic hypoglycemia with coma", "Type 2 diabetes with hypoglycemia with coma"])
def test_diabetic_hypoglycemia_with_coma_still_codes_e1x_641(orch, mention):
    res = run(orch, f"Age: 45 years\nSex: Male\nDiagnosis:\n{mention}\n")
    code = res.diagnoses[0].codes[0].code
    assert code.startswith("E1") and code.endswith(".641"), code


@store
def test_hepatic_failure_keeps_without_coma_and_drops_with_coma_alternatives(orch):
    res = run(orch, "Age: 60 years\nSex: Male\nDiagnosis:\nHepatic failure\n")
    d = res.diagnoses[0]
    codes = [c.code for c in d.codes]
    assert codes[0] == "K72.90", codes
    assert not any(c in codes for c in ("K72.11", "K70.41", "K72.91", "K72.01")), codes


@pytest.mark.parametrize("title", ["Coma scale, best verbal response, oriented, unspecified time",
                                   "Glasgow coma scale score 3-8, at arrival to emergency department"])
def test_coma_scale_titles_do_not_add_coma(title):
    d = _diag("GCS 7", _c("R40.X", title, 0.95), _c("R40.Y", "Glasgow coma scale score 13-15"))
    plausibility.apply_qualifiers([d], "GCS 7 on arrival")
    plausibility.drop_overspecified_selected([d], "GCS 7 on arrival")
    assert [c.code for c in d.codes] == ["R40.X", "R40.Y"]


def test_other_coma_without_gcs_still_adds_coma():
    # R40.244 "Other coma, without documented Glasgow coma scale score ..." asserts coma.
    assert plausibility.unsupported_qualifier(
        "Other coma, without documented Glasgow coma scale score, or with partial score reported",
        "Diagnosis:\nDrowsy", selected=True) == "coma"


# ---------------------------------------------------------------- RB-24 review-of-systems statements
def _lines(res, text):
    return {text[x.start:x.end]: (x.status, x.reason) for x in res.line_accounting}


def _dx_texts(res):
    return [d.documented_text.lower() for d in res.diagnoses]


@store
@pytest.mark.parametrize("ros", [
    "Review of systems otherwise unremarkable.",
    "Review of systems otherwise unremarkable",
    "ROS negative",
    "ROS: negative",
    "ROS - all other systems negative",
    "Review of systems: all other systems negative",
    "Review of systems: unremarkable",
    "ROS otherwise negative.",
    "Systemic review: NAD",
    "ROS: non-contributory",
    "- ROS negative",
])
@pytest.mark.parametrize("where", ["complaints", "diagnosis", "unheaded"])
def test_negative_ros_statement_is_a_ros_line_not_a_diagnosis(orch, ros, where):
    body = {"complaints": f"Complaints:\n{ros}\nDiagnosis:\nRenal colic\n",
            "diagnosis": f"Diagnosis:\nRenal colic\n{ros}\n",
            "unheaded": f"{ros}\nRenal colic\n"}[where]
    text = f"Age: 50 years\nSex: Male\n{body}"
    res = run(orch, text)
    assert _dx_texts(res) == ["renal colic"], (ros, where, _dx_texts(res))
    assert _lines(res, text)[ros] == ("used", "review_of_systems"), _lines(res, text)
    assert not any(r.startswith("uninterpreted_lines") for r in res.routing_reasons), res.routing_reasons


@store
def test_rb24_dev_note_shape(orch):
    text = ("Date: Oct 22, 2026\nAge: 87 years\nfemale\nComplaints:\nReview of systems otherwise unremarkable.\n"
            "Allergies:\nClinical impression - Renal colic. Nephrotic syndrome.\nCap Omeprazole 20 mg OD x 14 days")
    res = run(orch, text)
    assert sorted(_dx_texts(res)) == ["nephrotic syndrome", "renal colic"]
    assert "rule_flag:no_code_candidate_above_threshold" not in res.routing_reasons


@pytest.mark.parametrize("ros,finding", [
    ("ROS: positive for cough, otherwise negative", "cough"),
    ("ROS positive for fever", "fever"),
    ("Review of systems: positive for chest pain; otherwise unremarkable", "chest pain"),
    ("ROS: all systems negative except for cough", "cough"),
    ("ROS: chest pain", "chest pain"),
])
def test_positive_ros_finding_stays_a_present_finding(orch, ros, finding):
    text = f"Age: 50 years\nSex: Male\nComplaints:\n{ros}\nDiagnosis:\nHypertension\n"
    res = run(orch, text)
    found = [d for d in res.diagnoses if d.documented_text.lower() == finding]
    assert found and found[0].assertion.value == "present", [(d.documented_text, d.assertion.value) for d in res.diagnoses]
    assert not any("review of systems" in t or t.startswith("ros") or "positive for" in t for t in _dx_texts(res))
    ev = found[0].evidence[0]
    assert text[ev.start:ev.end].lower() == finding                 # exact source span


def test_negative_ros_findings_stay_absent(orch):
    text = "Age: 50 years\nSex: Male\nComplaints:\nROS: negative for chest pain, fever\nDiagnosis:\nHypertension\n"
    res = run(orch, text)
    by = {d.documented_text.lower(): d.assertion.value for d in res.diagnoses}
    assert by.get("hypertension") == "present"
    assert all(v != "present" for k, v in by.items() if k != "hypertension"), by


@store
@pytest.mark.parametrize("dx,prefix", [("Rosacea", "L71"), ("Rose spots", None), ("Rosacea, systemic review pending", "L71")])
def test_ros_lead_is_word_boundary_only(orch, dx, prefix):
    text = f"Age: 50 years\nSex: Male\nDiagnosis:\n{dx}\n"
    res = run(orch, text)
    assert res.diagnoses and res.diagnoses[0].documented_text.lower().startswith("ros"), _dx_texts(res)
    if prefix:
        assert res.diagnoses[0].codes and res.diagnoses[0].codes[0].code.startswith(prefix)


def test_ros_lead_never_swallows_a_heading_later_on_the_same_line(orch):
    text = "Age: 50 years\nSex: Male\nROS: negative Diagnosis: Hypertension\n"
    res = run(orch, text)
    by = {d.documented_text.lower(): d.assertion.value for d in res.diagnoses}
    assert by.get("hypertension") == "present", by


# ---------------------------------------------------------------- alert precision, category (i) only
def _alerts(res, t):
    return [a for a in res.safety_alerts if a.alert_type.value == t]


def test_max_dose_limit_of_another_route_is_not_applied(orch):
    # Catalog limit 5 mg/day is for nitroglycerin's default route (sublingual); an oral 6.5 mg capsule BD
    # is not checked against it, and the unchecked dose is flagged, never silent.
    res = run(orch, "Age: 60 years\nSex: Male\nDiagnosis:\nStable angina\nRx:\nCap Nitroglycerin 6.5 mg BD x 30 days\n")
    assert not _alerts(res, "maximum_dose_exceeded"), [a.title for a in res.safety_alerts]
    med = next(m for m in res.medications if m.generic_name.lower() == "nitroglycerin")
    assert any(f.startswith("max_dose_reference_not_for_route") for f in med.parse_flags), med.parse_flags


def test_max_dose_on_the_limit_route_still_alerts(orch):
    res = run(orch, "Age: 60 years\nSex: Male\nDiagnosis:\nStable angina\nRx:\nNitroglycerin 3 mg sublingual TDS x 5 days\n")
    assert _alerts(res, "maximum_dose_exceeded"), [a.title for a in res.safety_alerts]


@pytest.mark.parametrize("rx", ["Tab Ibuprofen 800 mg QID x 5 days", "Ibuprofen 800 mg PO QID x 5 days",
                                "Tab Ibuprofen 800 mg QID x 5 days (route not written below)"])
def test_oral_max_dose_still_alerts(orch, rx):
    res = run(orch, f"Age: 40 years\nSex: Male\nDiagnosis:\nLow back pain\nRx:\n{rx}\n")
    assert any(a.severity.value == "major" for a in _alerts(res, "maximum_dose_exceeded")), [a.title for a in res.safety_alerts]


def test_lab_concentration_lines_in_a_diagnosis_section_are_not_medications(orch):
    text = ("58Y\nF\nComplaints:\n| GFR 109.3 mL/min/1.73m2 |\n| Cr 1.2 mg/dL |\n| RBS 103.7 mg/dL |\n"
            "| 1 | Acute appendicitis |\n| Tab Amlodipine 5 mg OD x 30 days | continue |\n")
    res = run(orch, text)
    assert [m.generic_name for m in res.medications] == ["Amlodipine"], [m.raw_text for m in res.medications]
    assert not _alerts(res, "therapeutic_duplication")
    lines = _lines(res, text)
    assert lines["| Cr 1.2 mg/dL |"][1] != "medication" and lines["| RBS 103.7 mg/dL |"][1] != "medication", lines


@pytest.mark.parametrize("rx,generic", [("Syp Paracetamol 120 mg/5 mL TDS x 3 days", "Acetaminophen"),
                                        ("Tab Metformin 500 mg BD x 30 days", "Metformin")])
def test_real_prescription_in_a_diagnosis_section_is_still_a_medication(orch, rx, generic):
    res = run(orch, f"Age: 40 years\nSex: Male\nComplaints:\nFever\n{rx}\n")
    assert generic in [m.generic_name for m in res.medications], [m.raw_text for m in res.medications]


def test_two_unresolved_names_sharing_a_token_are_not_a_duplicate_ingredient():
    from src.safety.clinical_checks import ClinicalChecks
    from src.schemas.canonical import DoseInfo, NormalizedMedication
    a = NormalizedMedication(raw_text="Cr 1.2 mg/dL", generic_name="Cr /dL", dose=DoseInfo(value=1.2, unit="mg"))
    b = NormalizedMedication(raw_text="RBS 103.7 mg/dL", generic_name="RBS /dL", dose=DoseInfo(value=103.7, unit="mg"))
    alerts, _ = ClinicalChecks().run([a, b], [], {}, [])
    assert not [x for x in alerts if x.alert_type.value == "therapeutic_duplication"]


def test_same_unresolved_drug_twice_is_still_a_duplicate():
    from src.safety.clinical_checks import ClinicalChecks
    from src.schemas.canonical import DoseInfo, NormalizedMedication
    a = NormalizedMedication(raw_text="Zorblax 10 mg BD", generic_name="Zorblax", dose=DoseInfo(value=10, unit="mg"))
    b = NormalizedMedication(raw_text="Zorblax 20 mg OD", generic_name="Zorblax", dose=DoseInfo(value=20, unit="mg"))
    alerts, _ = ClinicalChecks().run([a, b], [], {}, [])
    assert [x for x in alerts if x.alert_type.value == "therapeutic_duplication"]


def test_two_resolved_prescriptions_of_one_ingredient_still_duplicate(orch):
    res = run(orch, "Age: 50 years\nSex: Male\nDiagnosis:\nHyperlipidemia\nRx:\nTab Atorvastatin 40 mg HS x 30 days\n"
                    "Tab Atorvastatin 20 mg HS x 30 days\n")
    assert _alerts(res, "therapeutic_duplication")
