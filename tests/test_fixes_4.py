"""fixes-4 (ADR 0006).

RB-20 BRU-4 merge guard: merge_duplicate_alerts() never folds two different rules into one SEVERE alert;
each severe alert keeps its own override requirement. Exact duplicates of one rule, and non-severe alerts
with the same type and drug set, still merge (KG-005 stays fixed).

RB-21 negated-prefix qualifiers: a mention with "non-" / "non " / "nonX" / inner "not X" / "without X"
never retrieves or selects a code whose title asserts X ("non-alcoholic fatty liver" never gets K70.x).
Expected codes are taken from the FY2027 tabular and index (not from the request):
  NAFLD -> K76.0 (inclusion "Nonalcoholic fatty liver disease (NAFLD)"; index Fatty > liver NEC > nonalcoholic)
  NASH -> K75.81 (index Steatohepatitis (nonalcoholic) (NASH)); alcoholic fatty liver -> K70.0
  non-infective gastroenteritis -> K52.9 (index Gastroenteritis (noninfectious))
  non-diabetic hypoglycemia -> E16.2 (index Hypoglycemia (spontaneous); "nondiabetic" only under coma -> E15)
  noncompliance with medication -> Z91.14x (index Noncompliance > with > medication regimen NEC -> Z91.148)
  non-small cell lung cancer -> C34.9x; non-Hodgkin lymphoma -> C85.9x; NSTEMI -> I21.4

RB-22 advice / instruction lines are not diagnoses: decided on the whole line (lead word, ADVICE /
FOLLOW_UP / Plan section, status cell beside a medication), before compound splitting. Medication
extraction from the same line is never suppressed; "Assessment and Plan" / "A&P" / "Impression and Plan"
remain diagnosis sections; numbered diagnoses under "Plan:" are still extracted.
"""
import pytest

from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.safety.merge import merge_duplicate_alerts
from src.schemas.canonical import AlertSeverity, AlertType, SafetyAlert
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM FY2027 store")


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def run(orch, text):
    return orch.process_document(text, document_id="t", date_of_service="2026-11-01")


def _alert(t, sev, drugs, rule, title="t", msg="m", src="S"):
    return SafetyAlert(alert_type=t, severity=sev, title=title, message=msg, implicated_drugs=drugs,
                       source_reference=src, clinical_rationale="r", rule_id=rule,
                       action_required=sev in (AlertSeverity.MAJOR, AlertSeverity.CONTRAINDICATED))


# ---------------------------------------------------------------- RB-20 BRU-4 merge guard
def test_two_different_severe_rules_on_the_same_drugs_stay_two_alerts():
    a = _alert(AlertType.DRUG_ALLERGY, AlertSeverity.CONTRAINDICATED, ["Amoxicillin"], "allergy:direct:penicillin")
    b = _alert(AlertType.DRUG_ALLERGY, AlertSeverity.CONTRAINDICATED, ["amoxicillin"], "allergy:same:amoxicillin")
    out = merge_duplicate_alerts([a, b])
    assert len(out) == 2 and all(x.action_required for x in out)
    assert {x.rule_id for x in out} == {"allergy:direct:penicillin", "allergy:same:amoxicillin"}


def test_two_different_severe_ddi_rules_on_the_same_pair_stay_two_alerts():
    a = _alert(AlertType.DDI, AlertSeverity.MAJOR, ["Warfarin", "Ibuprofen"], "DDI-C05")
    b = _alert(AlertType.DDI, AlertSeverity.CONTRAINDICATED, ["ibuprofen", "warfarin"], "DDI-X99")
    assert len(merge_duplicate_alerts([a, b])) == 2


def test_exact_duplicates_of_one_severe_rule_merge():
    a = _alert(AlertType.MAX_DOSE, AlertSeverity.MAJOR, ["Paracetamol"], "dose:max:paracetamol", src="S1")
    b = _alert(AlertType.MAX_DOSE, AlertSeverity.MAJOR, ["Paracetamol"], "dose:max:paracetamol", src="S2")
    out = merge_duplicate_alerts([a, b])
    assert len(out) == 1 and "S1" in out[0].source_reference and "S2" in out[0].source_reference


def test_non_severe_alerts_with_the_same_type_and_drugs_still_merge():
    a = _alert(AlertType.HIGH_ALERT, AlertSeverity.MINOR, ["Tramadol"], "r1")
    b = _alert(AlertType.HIGH_ALERT, AlertSeverity.MINOR, ["Tramadol"], "r2")
    assert len(merge_duplicate_alerts([a, b])) == 1


def test_a_severe_alert_never_absorbs_a_non_severe_alert_of_another_rule():
    a = _alert(AlertType.PREGNANCY_LACTATION, AlertSeverity.MAJOR, ["Lisinopril"], "pregnancy:lisinopril")
    b = _alert(AlertType.PREGNANCY_LACTATION, AlertSeverity.MODERATE, ["Lisinopril"], "lactation:lisinopril")
    out = merge_duplicate_alerts([a, b])
    assert sorted(x.severity.value for x in out) == ["major", "moderate"]


def test_a_lower_grade_copy_of_the_same_severe_rule_joins_it():
    # the same interaction graded moderate by one source and major by another: one alert, major
    a = _alert(AlertType.DDI, AlertSeverity.MODERATE, ["Warfarin", "Ibuprofen"], "DDI-C05", src="S1")
    b = _alert(AlertType.DDI, AlertSeverity.MAJOR, ["ibuprofen", "warfarin"], "DDI-C05", src="S2")
    out = merge_duplicate_alerts([a, b])
    assert len(out) == 1 and out[0].severity == AlertSeverity.MAJOR and out[0].action_required


def test_severe_alert_without_rule_id_is_never_merged_with_another_rule():
    a = _alert(AlertType.DRUG_DISEASE, AlertSeverity.MAJOR, ["X"], None, title="Drug-Disease Contraindication: X with A")
    b = _alert(AlertType.DRUG_DISEASE, AlertSeverity.MAJOR, ["X"], None, title="Drug-Disease Contraindication: X with B")
    assert len(merge_duplicate_alerts([a, b])) == 2


def test_pipeline_class_allergy_and_same_substance_allergy_stay_two_severe_alerts(orch):
    res = run(orch, "Allergies: Penicillin, Amoxicillin\nDiagnosis: Tonsillitis\nRx:\nCap Amoxicillin 500mg TDS x 5 days\n")
    al = [a for a in res.safety_alerts if a.alert_type.value == "drug_allergy"]
    assert len(al) == 2, [(a.title, a.rule_id) for a in al]
    assert all(a.severity.value == "contraindicated" and a.action_required for a in al)
    assert len({a.rule_id for a in al}) == 2


def test_tramadol_still_has_one_high_alert_alert(orch):
    res = run(orch, "Allergies: NKDA\nDiagnosis: Pain\nRx:\nTab Tramadol 50mg TDS\nTab Tramadol 50mg SOS\n")
    assert len([a for a in res.safety_alerts if a.alert_type.value == "high_alert_medication"]) == 1


def test_every_alert_carries_a_rule_id(orch):
    res = run(orch, "Age: 70 years\nAllergies: Penicillin\nDiagnosis: Pain, depression\nRx:\n"
                    "Tab Sertraline 50mg OD\nTab Tramadol 50mg TDS\nCap Amoxicillin 500mg TDS\n")
    assert res.safety_alerts and all(a.rule_id for a in res.safety_alerts), \
        [(a.alert_type.value, a.title) for a in res.safety_alerts if not a.rule_id]


# ---------------------------------------------------------------- RB-21 negated-prefix qualifiers (helper)
from src.nlp.negated_qualifiers import negated_stems, title_asserts   # noqa: E402


@pytest.mark.parametrize("mention,title,hit", [
    ("Non-alcoholic fatty liver disease", "Alcoholic fatty liver", "alcoholic"),
    ("Non alcoholic fatty liver disease", "Alcoholic liver disease, unspecified", "alcoholic"),
    ("nonalcoholic fatty liver disease", "Alcoholic fatty liver", "alcoholic"),
    ("Non-alcoholic fatty liver disease", "Fatty (change of) liver, not elsewhere classified", None),
    ("Non-alcoholic steatohepatitis", "Nonalcoholic steatohepatitis (NASH)", None),     # negated in the title too
    ("Non-diabetic hypoglycemia", "Type 2 diabetes mellitus with hypoglycemia without coma", "diabetes"),
    ("Non-diabetic hypoglycemia", "Other non-diabetic proliferative retinopathy, right eye", None),
    ("Non-infective gastroenteritis", "Infectious gastroenteritis and colitis, unspecified", "infectious"),
    ("Non-infective gastroenteritis", "Noninfective gastroenteritis and colitis, unspecified", None),
    ("Hypoglycemia without diabetes", "Type 1 diabetes mellitus with hypoglycemia without coma", "diabetes"),
    ("Hypoglycemia, not diabetic", "Type 2 diabetes mellitus with hypoglycemia with coma", "diabetes"),
    ("Non-ST elevation myocardial infarction", "ST elevation (STEMI) myocardial infarction of anterior wall", "ST"),
    ("Non-ST elevation myocardial infarction", "Non-ST elevation (NSTEMI) myocardial infarction", None),
    ("Non-Hodgkin lymphoma", "Hodgkin lymphoma, unspecified, unspecified site", "Hodgkin"),
    ("Non-Hodgkin lymphoma", "Non-Hodgkin lymphoma, unspecified, unspecified site", None),
    # controls: the negation is part of the condition itself, never excludes its own codes
    ("Nonunion of fracture", "Pathological fracture, unspecified site, subsequent encounter for fracture with nonunion", None),
    ("Non-small cell lung cancer", "Malignant neoplasm of unspecified part of unspecified bronchus or lung", None),
    ("Noncompliance with medication", "Patient's other noncompliance with medication regimen", None),
    ("Alcoholic fatty liver", "Alcoholic fatty liver", None),                            # no negation at all
])
def test_title_asserts_a_negated_qualifier(mention, title, hit):
    got = title_asserts(title, negated_stems(mention))
    assert (got.lower() if got else None) == (hit.lower() if hit else None), (mention, title, got)


def test_no_negation_means_no_stems():
    assert negated_stems("Alcoholic fatty liver") == frozenset()
    assert negated_stems("Type 2 diabetes mellitus") == frozenset()


# ---------------------------------------------------------------- RB-21 pipeline (FY2027 store)
def _dx(res, text):
    return next(d for d in res.diagnoses if d.documented_text.lower().startswith(text.lower()[:12]))


def _pool(orch, text):
    cat = get_icd_catalog()
    return [c["code"] for c in orch.icd_retriever.candidate_pool(cat, text)]


@store
@pytest.mark.parametrize("mention,expected,banned", [
    ("Non-alcoholic fatty liver disease", "K76.0", ("K70",)),
    ("Non alcoholic fatty liver disease", "K76.0", ("K70",)),
    ("NAFLD", "K76.0", ("K70",)),
    ("NASH", "K75.81", ("K70",)),
    ("Non-alcoholic steatohepatitis", "K75.81", ("K70",)),
    ("Alcoholic fatty liver", "K70.0", ()),
    ("Non-diabetic hypoglycemia", "E16.2", ("E08", "E09", "E10", "E11", "E13")),   # RB-23 fixed in fixes-5 (E15: test_fixes_5)
    ("Non-infective gastroenteritis", "K52.9", ("A09",)),
    ("Hypoglycemia without diabetes", "E16.2", ("E08", "E09", "E10", "E11", "E13")),
])
def test_negated_prefix_mentions_never_retrieve_or_select_the_positive_code(orch, mention, expected, banned):
    res = run(orch, f"Age: 45 years\nSex: Male\nDiagnosis:\n{mention}\n")
    d = res.diagnoses[0]
    codes = [c.code for c in d.codes + d.additional_codes]
    assert codes and (expected is None or codes[0] == expected), (mention, codes, d.rule_flags)
    if banned:
        assert not any(c.startswith(banned) for c in codes), codes
        assert not any(c.startswith(banned) for c in _pool(orch, mention)), _pool(orch, mention)


@store
def test_non_diabetic_hypoglycemia_codes_e16_2(orch):
    # RB-23 (fixes-5): E15 "Nondiabetic hypoglycemic coma" adds coma, which is not documented
    # (coma qualifier, data/coding/alternative_qualifiers.json); FY2027 index gives E16.2 for hypoglycemia NOS.
    res = run(orch, "Age: 45 years\nSex: Male\nDiagnosis:\nNon-diabetic hypoglycemia\n")
    assert res.diagnoses[0].codes[0].code == "E16.2"


@store
@pytest.mark.parametrize("mention,prefix", [
    ("Non-small cell lung cancer", "C34"),
    ("Noncompliance with medication", "Z91.14"),
    ("Non-ST elevation myocardial infarction", "I21.4"),
    ("Non-Hodgkin lymphoma", "C85.9"),
])
def test_negated_prefix_controls_still_code(orch, mention, prefix):
    res = run(orch, f"Age: 60 years\nSex: Male\nDiagnosis:\n{mention}\n")
    codes = [c.code for c in res.diagnoses[0].codes]
    assert codes and codes[0].startswith(prefix), (mention, codes)


@store
def test_nonunion_keeps_its_nonunion_codes(orch):
    pool = get_icd_catalog().search_candidates("nonunion of fracture", top_k=20)
    nonunion = [c["code"] for c in pool if "nonunion" in c["title"].lower()]
    kept = _pool(orch, "nonunion of fracture")
    assert nonunion and all(c in kept for c in nonunion if c in [x["code"] for x in pool][:len(kept)]), (nonunion, kept)
    res = run(orch, "Age: 60 years\nSex: Male\nDiagnosis:\nNonunion of fracture\n")
    assert not any(f.startswith("ADVISORY_NEGATED_QUALIFIER") for f in res.diagnoses[0].rule_flags)


# ---------------------------------------------------------------- RB-22 advice lines are not diagnoses
ADVICE_NOTES = [
    "Age: 30 years\nSex: Female\nComplaints:\nAdvised adequate hydration and rest.\nAllergies: NKDA\n",
    "Age: 30 years\nSex: Female\nDiagnosis:\nViral fever\nAdvised adequate hydration and rest.\n",
    "Age: 30 years\nfemale\nAdvised adequate hydration and rest.​\nPlan discussed with patient, who agrees.​\n",
    "Age: 30 years\nSex: Male\nDiagnosis:\nViral fever\nAdvice:\nRest, fluids\n",
    "Age: 30 years\nSex: Male\nDiagnosis:\nViral fever\nPlan:\nRest, fluids\nFollow up in two weeks or earlier if worse.\n",
    "Age: 30 years\nSex: Male\nComplaints:\nFollow up in two weeks or earlier if worse.\n",
    "Age: 30 years\nSex: Male\nComplaints:\nPlan discussed with patient, who agrees.\n",
]
ADVICE_WORDS = ("rest", "fluids", "hydration", "follow up", "plan discussed", "continue")


@pytest.mark.parametrize("note", ADVICE_NOTES)
def test_advice_lines_are_not_diagnoses(orch, note):
    res = run(orch, note)
    bad = [d.documented_text for d in res.diagnoses
           if any(w in d.documented_text.lower() for w in ADVICE_WORDS)]
    assert not bad, bad
    for la in res.line_accounting:
        txt = res.raw_text[la.start:la.end].lower()
        if txt.startswith(("advised", "follow up", "plan discussed", "rest, fluids")):
            assert la.status in ("used", "ignored") and la.reason == "advice", (txt, la.status, la.reason)


def test_status_cell_beside_a_medication_is_not_a_diagnosis_and_the_drug_is_kept(orch):
    res = run(orch, "Age: 50 years\nSex: Male\nComplaints:\n| Tab Atorvastatin 40 mg HS x 30 days | continue |\n")
    assert not [d for d in res.diagnoses if "continue" in d.documented_text.lower()]
    assert any(m.generic_name.lower() == "atorvastatin" for m in res.medications)


def test_advice_lead_never_stops_medication_extraction(orch):
    res = run(orch, "Age: 50 years\nSex: Male\nDiagnosis:\nType 2 diabetes mellitus\nContinue Tab Metformin 500mg BD\n")
    met = [m for m in res.medications if m.generic_name.lower() == "metformin"]
    assert met and met[0].frequency, [(m.generic_name, m.frequency) for m in res.medications]
    assert not [d for d in res.diagnoses if "continue" in d.documented_text.lower()]


@pytest.mark.parametrize("heading", ["Assessment and Plan:", "A&P:", "Impression and Plan:", "Assessment & Plan:"])
def test_assessment_and_plan_headings_stay_diagnosis_sections(orch, heading):
    res = run(orch, f"Age: 50 years\nSex: Male\n{heading}\nType 2 diabetes mellitus\nEssential hypertension\n")
    texts = [d.documented_text for d in res.diagnoses]
    assert "Type 2 diabetes mellitus" in texts and "Essential hypertension" in texts, texts


def test_numbered_diagnoses_under_plan_are_still_extracted(orch):
    res = run(orch, "Age: 50 years\nSex: Male\nPlan:\n1. Type 2 DM - continue metformin\n2. Hypertension - review in 2 weeks\n")
    texts = [d.documented_text.lower() for d in res.diagnoses]
    assert any("type 2 dm" in t or "diabetes" in t for t in texts), texts
    assert any("hypertension" in t for t in texts), texts
    assert not any("continue" in t or "review" in t for t in texts), texts


@pytest.mark.parametrize("dx", ["Rest angina", "Restless legs syndrome", "Diet-controlled diabetes", "Fluid overload"])
def test_diagnoses_that_contain_advice_words_are_kept(orch, dx):
    res = run(orch, f"Age: 60 years\nSex: Male\nDiagnosis:\n{dx}\n")
    assert [d.documented_text for d in res.diagnoses] == [dx]
