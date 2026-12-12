"""fixes-6 (ADR 0006).

1. INFO severity tier (user decision 2026-12-11): a DDInter pair with level "Unknown" (no severity) is an
   informational alert, "Interaction listed, severity not graded": visible in the UI and FHIR, never
   action-required, never an override, never a routing reason on its own. A graded finding for the same
   pair (curated, pharmacist-reviewed, or DDInter graded) wins. alert_precision counts actionable
   (non-INFO) alerts; info alerts are reported separately.
2. Coma evidence respects assertion: "no coma", "h/o coma", "risk of coma" do not document coma (existing
   AssertionDetector, now with hypothetical triggers).
3. RB-25: a selected code whose title adds a side (where side is a coding axis) or a symptom ("with pain",
   "with ulcer", "with inflammation") the diagnosis does not document is dropped. Documented = on the
   diagnosis's own line (other diagnoses' text on that line excluded), on a heading line that directly owns
   it ("Right knee:" then the diagnosis), or in a side cell of the same table row. Nothing else counts.
   Expected codes from the FY2027 index: Varix (lower limb) -> I83.90 (Varicose, vein -> see Varix);
   Presbycusis -> H91.1- (unspecified ear H91.10).
4. RB-26 / RB-27: a lab line under Complaints is not a diagnosis; a prescription line is never lab-like.
"""
import json

import pytest

from src.coding import plausibility
from src.evaluation import metrics
from src.evaluation.schema import GoldAlert, GoldRecord
from src.nlp.assertion import AssertionDetector
from src.nlp.line_accounting import is_lab_like
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator, route
from src.safety.ddi_checker import DDIChecker
from src.safety.interaction_sources import CuratedRuleSource
from src.safety.merge import alerts_needing_override, merge_duplicate_alerts
from src.schemas.canonical import (AlertSeverity, AlertType, AssertionType, CodeCandidate, CodedDiagnosis,
                                   CodingStatus, EvidenceSpan, OverallStatus, PipelineResult, SafetyAlert)
from src.schemas.fhir import build_fhir_bundle
from src.terminology.loader import get_icd_catalog
from tests.test_phase_b_ddinter import med, stores  # noqa: F401  (fixture: a small DDInter store)

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM FY2027 store")
NOT_GRADED = "Interaction listed, severity not graded"


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def run(orch, text):
    return orch.process_document(text, document_id="t", date_of_service="2026-11-01")


def _codes(res, text):
    return [[c.code for c in d.codes] for d in res.diagnoses if d.documented_text == text]


def _first(res, text):
    got = _codes(res, text)
    assert got, [(d.documented_text, [c.code for c in d.codes]) for d in res.diagnoses]
    return got[0][0] if got[0] else None


# ================================================================ 1. INFO tier
def _rules(tmp_path, *rules):
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(list(rules)), encoding="utf-8")
    return CuratedRuleSource(p)


def _rule(severity, **kw):
    return dict({"drug_a": "Albuterol", "drug_b": "Tramadol", "severity": severity, "title": "Graded",
                 "message": "Graded by a curated rule.", "clinical_rationale": "r", "source_reference": "label",
                 "version": "T1", "id": "DDI-T1"}, **kw)


def _albuterol_tramadol():
    return [med("Albuterol", "435"), med("Tramadol", "10689")]


def test_unknown_level_is_info_and_never_action_required(stores):
    _, _, dd = stores
    f = dd.find(_albuterol_tramadol())
    assert len(f) == 1
    assert f[0].severity == AlertSeverity.INFO and not f[0].action_required
    assert NOT_GRADED in f[0].title


def test_info_alert_is_shown_with_the_not_graded_label(stores, tmp_path):
    _, _, dd = stores
    alerts = DDIChecker(sources=[_rules(tmp_path), dd]).check_interactions(_albuterol_tramadol())
    assert len(alerts) == 1
    a = alerts[0]
    assert a.alert_type == AlertType.DDI and a.severity == AlertSeverity.INFO and not a.action_required
    assert NOT_GRADED in a.title


@pytest.mark.parametrize("severity,action", [("moderate", True), ("minor", False), ("major", True)])
def test_a_graded_source_wins_over_unknown(stores, tmp_path, severity, action):
    _, _, dd = stores
    curated = _rules(tmp_path, _rule(severity, action_required=action))
    alerts = DDIChecker(sources=[curated, dd]).check_interactions(_albuterol_tramadol())
    assert len(alerts) == 1
    a = alerts[0]
    assert a.severity == AlertSeverity(severity)
    assert a.action_required is action            # the ungraded listing adds no action requirement
    assert "label" in a.source_reference and "DD5" in a.source_reference   # both sources cited


def _alert(sev, action, drugs=("Albuterol", "Tramadol"), rule_id=None, title="DDI"):
    return SafetyAlert(alert_type=AlertType.DDI, severity=sev, title=title, message="m", implicated_drugs=list(drugs),
                       clinical_rationale="r", source_reference="s", action_required=action, rule_id=rule_id)


def test_merge_keeps_the_graded_alert_over_an_info_copy():
    out = merge_duplicate_alerts([_alert(AlertSeverity.INFO, False, rule_id="ddinter:x"),
                                  _alert(AlertSeverity.MODERATE, True, rule_id="DDI-1")])
    assert len(out) == 1 and out[0].severity == AlertSeverity.MODERATE and out[0].action_required


def _result(*alerts):
    return PipelineResult(document_id="t", safety_alerts=list(alerts))


def test_info_alert_never_routes_and_never_needs_an_override():
    r = _result(_alert(AlertSeverity.INFO, False))
    assert route(r) == [] and r.overall_status == OverallStatus.READY_FOR_QUICK_APPROVAL
    assert alerts_needing_override(r.safety_alerts) == []
    sev = _alert(AlertSeverity.MAJOR, True, rule_id="DDI-2")
    assert alerts_needing_override([sev, _alert(AlertSeverity.INFO, False)]) == [sev]


def test_fhir_detected_issue_for_info_is_low_with_the_label():
    a = _alert(AlertSeverity.INFO, False, title=f"DDI: Albuterol + Tramadol ({NOT_GRADED} (DDInter))")
    bundle = build_fhir_bundle(_result(a))
    issues = [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "DetectedIssue"]
    assert len(issues) == 1
    assert issues[0]["severity"] == "low"                     # R4 DetectedIssue.severity: high | moderate | low
    assert issues[0]["detail"].startswith(NOT_GRADED)


def _gold(*expected):
    return GoldRecord(record_id="g", patient_key="p", doctor_key="d", provenance="synthetic_fixture", text="x",
                      expected_alerts=list(expected))


def _pred(*alerts):
    return {"diagnoses": [], "medications": [], "alerts": [
        {"alert_type": a.alert_type.value, "severity": a.severity.value, "drugs": a.implicated_drugs} for a in alerts]}


def test_info_alert_never_satisfies_an_expected_alert():
    g = GoldAlert(alert_type="drug_drug_interaction", min_severity="minor", drugs=["Albuterol", "Tramadol"])
    p = _pred(_alert(AlertSeverity.INFO, False))["alerts"][0]
    assert not metrics._alert_matches(g, p, check_severity=True)


def test_alert_precision_counts_actionable_alerts_and_reports_info_separately():
    gold = _gold(GoldAlert(alert_type="drug_drug_interaction", min_severity="moderate", drugs=["Warfarin", "Aspirin"]))
    pred = _pred(_alert(AlertSeverity.MAJOR, True, drugs=("Warfarin", "Aspirin")),
                 _alert(AlertSeverity.INFO, False), _alert(AlertSeverity.INFO, False, drugs=("A", "B")))
    m = metrics.evaluate([(gold, pred)])
    assert m["alert_precision"]["value"] == 1.0 and m["alert_precision"]["n"] == 1
    assert m["alert_precision_all_displayed"]["n"] == 3
    assert m["info_alerts"]["count"] == 2 and m["info_alerts"]["matching_gold"] == 0


# ================================================================ 2. coma evidence respects assertion
def _c(code, title, conf=0.9):
    return CodeCandidate(code=code, title=title, confidence=conf, status=CodingStatus.NEEDS_REVIEW)


def _diag(text, *cands, span=None):
    ev = [EvidenceSpan(start=span[0], end=span[1], text=text)] if span else []
    return CodedDiagnosis(documented_text=text, codes=list(cands), evidence=ev)


def _e15():
    return _diag("Non-diabetic hypoglycemia", _c("E15", "Nondiabetic hypoglycemic coma", 0.95),
                 _c("E16.2", "Hypoglycemia, unspecified"))


@pytest.mark.parametrize("doc", [
    "No coma\nDiagnosis:\nNon-diabetic hypoglycemia",
    "Patient denies coma.\nDiagnosis:\nNon-diabetic hypoglycemia",
    "h/o coma\nDiagnosis:\nNon-diabetic hypoglycemia",
    "History of coma in 2019.\nDiagnosis:\nNon-diabetic hypoglycemia",
    "Advised family about risk of coma.\nDiagnosis:\nNon-diabetic hypoglycemia",
    "Patient denies loss of consciousness.\nDiagnosis:\nNon-diabetic hypoglycemia",
    "Not unresponsive at any time\nDiagnosis:\nNon-diabetic hypoglycemia",
])
def test_not_asserted_coma_does_not_document_coma(doc):
    d = _e15()
    plausibility.drop_overspecified_selected([d], doc)
    assert [c.code for c in d.codes] == ["E16.2"], doc


@pytest.mark.parametrize("doc", [
    "Found unresponsive at home\nDiagnosis:\nNon-diabetic hypoglycemia",
    "Patient comatose on arrival\nDiagnosis:\nNon-diabetic hypoglycemia",
    "Diagnosis:\nHypoglycemic coma",
])
def test_asserted_coma_still_documents_coma(doc):
    d = _e15()
    plausibility.drop_overspecified_selected([d], doc)
    assert d.codes[0].code == "E15", doc


@pytest.mark.parametrize("text,phrase,expected", [
    ("Advised about risk of coma", "coma", AssertionType.HYPOTHETICAL),
    ("At risk of falls", "falls", AssertionType.HYPOTHETICAL),
    ("Watch for hypoglycaemia", "hypoglycaemia", AssertionType.HYPOTHETICAL),
    ("Monitor for bleeding", "bleeding", AssertionType.HYPOTHETICAL),
    ("Return in case of fever", "fever", AssertionType.HYPOTHETICAL),
    ("No coma", "coma", AssertionType.ABSENT),
    ("History of coma", "coma", AssertionType.HISTORICAL),
    ("Hypoglycemic coma", "coma", AssertionType.PRESENT),
    ("Fever since 3 days", "Fever", AssertionType.PRESENT),
    ("Risk factors: smoking", "smoking", AssertionType.PRESENT),
])
def test_assertion_detector_hypothetical_triggers(text, phrase, expected):
    s = text.index(phrase)
    assert AssertionDetector().detect_assertion(text, s, s + len(phrase)) == expected


@store
@pytest.mark.parametrize("doc,expected", [
    ("Diagnosis:\nNon-diabetic hypoglycemia\nNo coma", "E16.2"),
    ("Complaints:\nDenies loss of consciousness\nDiagnosis:\nNon-diabetic hypoglycemia", "E16.2"),
    ("Diagnosis:\nHypoglycemic coma", "E15"),
])
def test_coma_assertion_end_to_end(orch, doc, expected):
    res = run(orch, f"Age: 50 years\nSex: Male\n{doc}\n")
    codes = [d.codes[0].code for d in res.diagnoses if d.codes and d.assertion.value == "present"]
    assert expected in codes, [(d.documented_text, d.assertion.value, [c.code for c in d.codes]) for d in res.diagnoses]


# ================================================================ 3. RB-25 laterality / symptom (unit)
def _span(text, part):
    s = text.index(part)
    return (s, s + len(part))


@pytest.mark.parametrize("text,part,others,side,source", [
    ("Diagnosis:\nLeft ear presbycusis", "Left ear presbycusis", [], "left", "line"),
    ("Diagnosis:\nRight knee:\nOsteoarthritis of knee", "Osteoarthritis of knee", [], "right", "heading"),
    ("Diagnosis:\nRight knee:\nOsteoarthritis of knee\nGout", "Gout", [], "right", "heading"),
    ("Diagnosis:\n| Osteoarthritis knee | Side: Left |", "Osteoarthritis knee", [], "left", "side_cell"),
    ("Diagnosis:\n| 1 | Presbycusis | Right |", "Presbycusis", [], "right", "side_cell"),
    ("Diagnosis:\n| Presbycusis | Laterality: bilateral |", "Presbycusis", [], "bilateral", "side_cell"),
    # nothing else counts
    ("Diagnosis:\nRight knee OA\nVaricose veins of lower limbs", "Varicose veins of lower limbs", [], "right", None),
    ("Diagnosis:\nRight knee OA, varicose veins of lower limbs", "varicose veins of lower limbs",
     ["Right knee OA"], "right", None),
    ("Diagnosis:\n| Right knee OA | Varicose veins |", "Varicose veins", ["Right knee OA"], "right", None),
    ("Right knee pain since 2 weeks\nDiagnosis:\nOsteoarthritis of knee", "Osteoarthritis of knee", [], "right", None),
    ("Diagnosis:\nPresbycusis", "Presbycusis", [], "left", None),
    ("Diagnosis:\nLeft ear presbycusis", "Left ear presbycusis", [], "right", None),
])
def test_side_evidence_sources(text, part, others, side, source):
    got = plausibility.side_documented(text, _span(text, part), [_span(text, o) for o in others], side)
    assert got == source


@pytest.mark.parametrize("code,title,laterality,text,kept", [
    ("I50.810", "Right heart failure, unspecified", "right", "Diagnosis:\nHeart failure", True),   # side not an axis
])
def test_side_that_is_not_a_coding_axis_never_drops(code, title, laterality, text, kept):
    if not STORE:
        pytest.skip("needs the store's laterality metadata")
    d = _diag("Heart failure", _c(code, title, 0.95), _c("I50.9", "Heart failure, unspecified"),
              span=_span(text, "Heart failure"))
    plausibility.drop_overspecified_selected([d], text)
    assert (d.codes[0].code == code) is kept


@store
def test_undocumented_side_drops_to_the_next_candidate_and_flags_it():
    text = "Diagnosis:\nPresbycusis"
    d = _diag("Presbycusis", _c("H91.12", "Presbycusis, left ear", 0.95), _c("H91.13", "Presbycusis, bilateral"),
              _c("H91.11", "Presbycusis, right ear"), _c("H91.10", "Presbycusis, unspecified ear"),
              span=_span(text, "Presbycusis"))
    plausibility.drop_overspecified_selected([d], text)
    # the unspecified-ear code of the category takes the place; alternatives are untouched by laterality
    assert [c.code for c in d.codes] == ["H91.10", "H91.13", "H91.11"] and d.codes[0].rank == 1
    assert any(f.startswith("ADVISORY_QUALIFIER_NOT_DOCUMENTED") and "H91.12 (laterality)" in f for f in d.rule_flags)


@pytest.mark.parametrize("title,line,dropped", [
    ("Varicose veins of unspecified lower extremity with pain", "Varicose veins of legs", True),
    ("Varicose veins of unspecified lower extremity with pain", "Painful varicose veins", False),
    ("Varicose veins of unspecified lower extremity with pain", "Varicose veins, no pain", True),
    ("Varicose veins of unspecified lower extremity with ulcer of unspecified site", "Varicose veins", True),
    ("Varicose veins of unspecified lower extremity with ulcer of unspecified site", "Varicose veins with ulcer", False),
    ("Varicose veins of unspecified lower extremity with inflammation", "Varicose veins", True),
    ("Varicose veins of unspecified lower extremity with inflammation", "Inflamed varicose veins", False),
])
def test_symptom_qualifier_on_the_selected_code(title, line, dropped):
    text = f"Complaints:\nLeg pain\nDiagnosis:\n{line}"     # pain on ANOTHER line never counts
    d = _diag(line, _c("I83.8X", title, 0.95), _c("I83.90", "Asymptomatic varicose veins of unspecified lower extremity"),
              span=_span(text, line))
    plausibility.drop_overspecified_selected([d], text)
    assert (d.codes[0].code == "I83.90") is dropped


# ================================================================ 3. RB-25 end to end (store)
@store
@pytest.mark.parametrize("dx,expected", [
    ("Varicose veins of lower limbs", "I83.90"),
    ("Varicose veins of legs", "I83.90"),
    ("Varicose veins of lower extremities", "I83.90"),
    ("Left leg varicose veins with pain", "I83.812"),
    ("Presbycusis", "H91.10"),
    ("Bilateral presbycusis", "H91.13"),
    ("Left ear presbycusis", "H91.12"),
    ("Adhesive capsulitis of shoulder", "M75.00"),
    ("Unilateral primary osteoarthritis of knee", "M17.10"),
    ("Right heart failure", "I50.810"),
    ("Left bundle branch block", "I44.7"),
])
def test_rb25_codes(orch, dx, expected):
    res = run(orch, f"Age: 50 years\nSex: Male\nDiagnosis:\n{dx}\n")
    assert _first(res, dx) == expected


@store
def test_documented_side_elsewhere_does_not_carry_over(orch):
    res = run(orch, "Age: 50 years\nSex: Male\nDiagnosis:\nRight knee OA\nVaricose veins of lower limbs\n")
    assert _first(res, "Right knee OA") == "M17.11"
    assert _first(res, "Varicose veins of lower limbs") == "I83.90"


@store
@pytest.mark.parametrize("body,dx,expected", [
    ("Right knee:\nUnilateral primary osteoarthritis of knee", "Unilateral primary osteoarthritis of knee", "M17.11"),
    ("Right ear:\nPresbycusis", "Presbycusis", "H91.11"),
    ("| Presbycusis | Side: Left |", "Presbycusis", "H91.12"),
    ("| 1 | Presbycusis | Right |", "Presbycusis", "H91.11"),
])
def test_owning_heading_or_side_cell_documents_the_side(orch, body, dx, expected):
    res = run(orch, f"Age: 50 years\nSex: Male\nDiagnosis:\n{body}\n")
    assert _first(res, dx) == expected
    # the heading / side cell is the diagnosis's side, not a diagnosis of its own
    assert [d.documented_text for d in res.diagnoses] == [dx]


@store
def test_side_heading_line_is_accounted(orch):
    text = "Age: 50 years\nSex: Male\nDiagnosis:\nRight knee:\nUnilateral primary osteoarthritis of knee\n"
    res = run(orch, text)
    lines = {text[x.start:x.end]: (x.status, x.reason) for x in res.line_accounting}
    assert lines["Right knee:"] == ("used", "laterality")


# ================================================================ 4. RB-26 / RB-27 lab lines
@pytest.mark.parametrize("line", [
    "Tab Metformin 500 mg BD x 30 days", "Atorvastatin 40 mg", "Inj Insulin 10 units SC HS",
    "Cap Omeprazole 20 mg OD", "Syp Paracetamol 120 mg/5 mL TDS", "Metformin 500 mg BD",
    "Fever 3 days", "Cough x 5 days", "Headache for 2 weeks", "Pain since 6 months",
])
def test_prescription_and_duration_lines_are_not_lab_like(line):
    assert not is_lab_like(line)


@pytest.mark.parametrize("line", [
    "Hb 11.2 g/dL", "INR 1.1", "GFR 109.3 mL/min/1.73m2", "Na+ 140 mmol/L", "Platelets 314.9 x10^9/L",
    "HbA1c 7.2%", "Potassium 4.8 mEq/L", "SGPT 19.2 U/L", "eGFR: 25 mL/min", "Cr 1.2 mg/dL", "FBS 104 mg/dL",
    "Urine pregnancy test: positive",
])
def test_lab_lines_stay_lab_like(line):
    assert is_lab_like(line)


@store
@pytest.mark.parametrize("complaints", [
    "INR 1.1", "Potassium 4.8 mEq/L", "| GFR 109.3 mL/min/1.73m2 |", "Platelets 314.9 x10^9/L",
    "| Na+ 140 mmol/L |", "| SGPT 19.2 U/L |",
])
def test_lab_line_under_complaints_is_not_a_diagnosis(orch, complaints):
    text = f"Age: 50 years\nSex: Male\nComplaints:\n{complaints}\nClinical impression - Renal colic\n"
    res = run(orch, text)
    assert [d.documented_text.lower() for d in res.diagnoses] == ["renal colic"], \
        [(d.documented_text, [c.code for c in d.codes]) for d in res.diagnoses]
    status = {text[x.start:x.end]: x.status for x in res.line_accounting}
    assert status[complaints] in ("used", "flagged")               # accounted, never dropped


@store
@pytest.mark.parametrize("complaints,finding", [
    ("Fever 101 F", "fever"), ("Fever 3 days", "fever"), ("Cough x 5 days", "cough"),
    ("CKD4", "ckd4"), ("DM 2", "dm 2"),       # a staged condition abbreviation is never a lab line
])
def test_symptom_with_a_number_under_complaints_stays_a_finding(orch, complaints, finding):
    res = run(orch, f"Age: 50 years\nSex: Male\nComplaints:\n{complaints}\nClinical impression - Renal colic\n")
    assert any(finding in d.documented_text.lower() for d in res.diagnoses), [d.documented_text for d in res.diagnoses]


@pytest.mark.parametrize("line,dx", [
    ("2. Hypertension - review in 2 weeks", "hypertension"),
    ("Asthma – follow up in 1 month", "asthma"),
])
def test_trailing_advice_after_a_dash_is_not_part_of_an_unheaded_diagnosis(orch, line, dx):
    # Before fixes-6 the whole line was (wrongly) lab-like ("... 2 weeks"), which hid this; RB-27 removed that.
    res = run(orch, f"Age: 50 years\nSex: Male\nPlan:\n{line}\n")
    texts = [d.documented_text.lower() for d in res.diagnoses]
    assert dx in texts and not any("review" in t or "follow" in t for t in texts), texts


@store
def test_prescription_row_under_complaints_stays_a_medication(orch):
    res = run(orch, "Age: 50 years\nSex: Male\nComplaints:\n| Na+ 140 mmol/L |\n"
                    "| Tab Propranolol 40 mg BD x 30 days | continue |\nClinical impression - Renal colic\n")
    assert [m.generic_name for m in res.medications] == ["Propranolol"]
    assert [d.documented_text.lower() for d in res.diagnoses] == ["renal colic"]
