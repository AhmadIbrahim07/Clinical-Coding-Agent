"""Labs through the whole pipeline: queries, flags, pregnancy test, and never a code from a lab value (Phase 2)."""
import pytest

from src.config import settings
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def run(orch, text):
    return orch.process_document(text)


ABNORMAL = ["K+ 6.4 mmol/L", "K+ 2.6", "Na+ 118", "Na 152", "Hb 7.1 g/dL", "Platelets 45 x10^9/L", "RBS 320 mg/dL", "FBS 150",
            "Glucose 48 mg/dL", "HbA1c 9.4%", "INR 6.5", "ALT 480 U/L", "AST 390", "eGFR 18 mL/min", "Pregnancy test: positive"]
FORBIDDEN = ("anemia", "anaemia", "diabetes", "hyperkal", "hypokal", "hyponat", "hypernat", "thrombocytop", "hepatitis",
             "kidney disease", "hypoglyc", "coagulopathy", "leading")


@pytest.mark.parametrize("line", ABNORMAL)
@pytest.mark.parametrize("head", ["Labs:\n", "Diagnosis:\n", "Complaints:\n", ""])
def test_a_lab_value_alone_never_gives_a_diagnosis_or_a_code_but_asks_the_clinician(orch, line, head):
    r = run(orch, f"Age: 50 years\nSex: Female\n{head}{line}\n")
    assert r.diagnoses == []
    assert len(r.clinician_queries) == 1, r.clinician_queries
    q = r.clinician_queries[0].lower()
    assert line.lower() in q and not any(w in q for w in FORBIDDEN), q


@pytest.mark.parametrize("line", ["K+ 4.1", "Na+ 140", "Hb 13.2 g/dL", "Platelets 250", "RBS 110 mg/dL", "HbA1c 5.4%", "INR 1.0",
                                  "ALT 30", "eGFR 95", "Pregnancy test: negative"])
def test_a_normal_value_asks_nothing(orch, line):
    assert run(orch, f"Age: 50 years\nSex: Female\nLabs:\n{line}\n").clinician_queries == []


def test_no_query_when_the_finding_is_already_documented(orch):
    base = "Age: 60 years\nSex: Male\nDiagnosis:\nType 2 diabetes mellitus without complications\nLabs:\n"
    qs = " ".join(run(orch, base + "HbA1c 9.1%\nRBS 300 mg/dL\n").clinician_queries)
    assert "HbA1c" not in qs and "RBS" not in qs
    qs = " ".join(run(orch, base.replace("Type 2 diabetes mellitus without complications", "No diabetes mellitus") + "HbA1c 9.1%\n").clinician_queries)
    assert "HbA1c 9.1%" in qs                      # a negated diagnosis documents nothing


def test_labs_are_in_the_result_with_the_inferred_unit_visible(orch):
    r = run(orch, "Age: 70 years\nSex: Male\nLabs:\nHb 12.5\nK+ 5.6\n")
    hb = next(x for x in r.labs if x.analyte == "hemoglobin")
    assert hb.value == 12.5 and hb.unit == "g/dL" and "unit_inferred" in hb.flags
    assert "potassium" in r.vitals_labs and r.vitals_labs["units_inferred"] == ["hemoglobin"]


def test_strict_mode_does_not_use_a_value_without_a_unit(orch, monkeypatch):
    monkeypatch.setattr(settings, "LAB_UNIT_INFERENCE", False)
    r = run(orch, "Age: 70 years\nSex: Male\nLabs:\nHb 8.5\n")
    assert r.clinician_queries == [] and [x.reason for x in r.line_accounting][-1] == "lab_unit_unclear"


def test_conflicting_values_go_to_review_and_the_dangerous_one_is_used(orch):
    r = run(orch, "Allergies: NKDA\nLabs:\nK+ 4.4\nPotassium 6.1\nRx:\nTab Spironolactone 25 mg OD x 30 days\n")
    assert "lab_conflicting_values:potassium" in r.review_flags
    assert any(a.issue == "hyperkalaemia" and "6.1" in a.title for a in r.safety_alerts)


# ------------------------------------------------------------------ pregnancy
def preg(orch, status, drug, dose="10 mg OD x 30 days"):
    return run(orch, f"Age: 28 years\nSex: Female\n{status}\nAllergies: NKDA\nRx:\nTab {drug} {dose}\n")


def of(r, kind="pregnancy_lactation_risk"):
    return [a for a in r.safety_alerts if a.alert_type.value == kind]


@pytest.mark.parametrize("drug, severity", [("Lisinopril", "major"), ("Isotretinoin", "contraindicated"),
                                            ("Valsartan", "major"), ("Simvastatin", "moderate")])
def test_a_positive_test_triggers_the_pregnancy_rules(orch, drug, severity):
    r = preg(orch, "Urine pregnancy test: positive", drug)
    assert [a.severity.value for a in of(r)] == [severity]
    assert "pregnancy_status" not in r.vitals_labs and "positive" in of(r)[0].clinical_rationale.lower()


def test_a_negative_test_answers_the_status_question(orch):
    r = preg(orch, "Urine pregnancy test: negative", "Lisinopril")
    assert of(r) == [] and "pregnancy_status_not_documented" not in r.review_flags
    assert "pregnancy_status_not_documented" in preg(orch, "", "Lisinopril").review_flags
    assert "pregnancy_status_not_documented" not in preg(orch, "", "Simvastatin").review_flags


def test_a_positive_test_that_conflicts_with_not_pregnant_is_flagged_and_treated_as_pregnant(orch):
    r = preg(orch, "Not pregnant\nPregnancy test: positive", "Lisinopril")
    assert "pregnancy_status_conflicts_with_test" in r.review_flags and of(r)


@pytest.mark.parametrize("line, generic", [
    ("Tab KCl 600 mg BD x 7 days", "potassium chloride"), ("Tab Slow-K 600 mg BD x 7 days", "potassium chloride"),
    ("Tab Divalproex 500 mg BD x 30 days", "valproate"),
    ("Tab Septran DS BD x 5 days", "sulfamethoxazole / trimethoprim"),
    ("Tab Co-trimoxazole 960 mg BD x 5 days", "sulfamethoxazole / trimethoprim"),
])
def test_common_names_of_lab_relevant_drugs_resolve(orch, line, generic):
    if orch.ner.rx_catalog.backend == "stub":
        pytest.skip("needs the RxNorm store")
    r = run(orch, f"Allergies: NKDA\nRx:\n{line}\n")
    assert [m.generic_name.lower() for m in r.medications] == [generic]
    assert "unresolved_drug" not in r.medications[0].parse_flags
