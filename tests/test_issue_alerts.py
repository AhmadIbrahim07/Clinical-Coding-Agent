"""One alert per clinical issue (Phase 2, user decisions D4 and D5; ADR 0007)."""
import pytest

from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.safety.merge import alerts_needing_override, finalize_alerts
from src.schemas.canonical import AlertSeverity, AlertType, NormalizedMedication, SafetyAlert

NOTE_71F = """Age: 71 years
Sex: Female
Allergies: NKDA
Diagnosis:
Heart failure
Labs:
eGFR 22 mL/min
K+ 5.4 mmol/L
Rx:
Tab Lisinopril 10 mg OD x 30 days
Tab Spironolactone 25 mg OD x 30 days
Tab Potassium chloride 600 mg BD x 30 days
Tab Furosemide 40 mg OD x 30 days
"""


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def al(kind, sev, drugs, title="t", action=True, **kw):
    return SafetyAlert(alert_type=AlertType(kind), severity=AlertSeverity(sev), title=title, message="m " + title,
                       implicated_drugs=drugs, clinical_rationale="r", source_reference="src " + title,
                       action_required=action, **kw)


def test_71f_gets_one_severe_potassium_alert_shown_first(orch):
    r = orch.process_document(NOTE_71F)
    first = r.safety_alerts[0]
    assert first.issue == "hyperkalaemia" and first in alerts_needing_override([first])
    assert "5.4" in first.title and first.implicated_drugs == ["Lisinopril", "Spironolactone", "Potassium chloride"]
    assert sum(a.issue == "hyperkalaemia" for a in r.safety_alerts) == 1
    kinds = {(c.alert_type.value, c.severity.value) for c in first.covers if c.kind == "issue"}
    assert ("drug_lab_risk", "major") in kinds and ("drug_drug_interaction", "major") in kinds
    assert ("renal_dose_adjustment", "contraindicated") in kinds and first.severity.value == "contraindicated"
    assert all(c.source_reference and c.drugs for c in first.covers)
    start = [a for a in r.safety_alerts if a.issue == "renal:lisinopril"]         # a different issue stays separate
    assert len(start) == 1 and start[0].severity.value == "moderate" and "starting dose" in start[0].message
    lis = next(m for m in r.medications if m.generic_name == "Lisinopril")
    assert first.id in [a.id for a in lis.alerts] and len([a for a in lis.alerts if a.issue == "hyperkalaemia"]) == 1
    assert not any(a.issue == "hyperkalaemia" for m in r.medications if m.generic_name == "Furosemide" for a in m.alerts)


def test_one_override_covers_the_issue_and_nothing_else(orch):
    r = orch.process_document(NOTE_71F + "Tab Sildenafil 50 mg OD x 5 days\nTab Nitroglycerin 0.5 mg SL PRN\n")
    severe = alerts_needing_override(r.safety_alerts)
    assert r.safety_alerts[0].issue == "hyperkalaemia"
    other = [a for a in severe if a.issue != "hyperkalaemia"]
    assert any({"Sildenafil", "Nitroglycerin"} == set(a.implicated_drugs) for a in other)
    covered = {c.title for c in r.safety_alerts[0].covers}
    assert not any("Sildenafil" in t for t in covered)


def test_an_issue_with_one_finding_is_left_as_it_is():
    a = al("drug_drug_interaction", "major", ["Lisinopril", "Spironolactone"], "DDI x", rule_id="DDI-C03")
    out = finalize_alerts([a])
    assert out == [a] and a.covers == [] and a.issue == "hyperkalaemia" and a.title == "DDI x"


def test_bleeding_groups_anticoagulant_pairs_but_not_a_different_risk():
    w_i = al("drug_drug_interaction", "major", ["Warfarin", "Ibuprofen"], "a", rule_id="1")
    w_a = al("drug_drug_interaction", "moderate", ["Warfarin", "Aspirin"], "b", rule_id="2")
    lith = al("drug_drug_interaction", "major", ["Lithium", "Ibuprofen"], "c", rule_id="3")
    nsaids = al("drug_drug_interaction", "moderate", ["Ibuprofen", "Naproxen"], "d", rule_id="4")
    out = finalize_alerts([w_i, w_a, lith, nsaids])
    assert [a.issue for a in out] == ["bleeding", None, None]
    assert out[0].implicated_drugs == ["Warfarin", "Ibuprofen", "Aspirin"]
    assert {(c.rule_id, c.severity.value) for c in out[0].covers} == {("1", "major"), ("2", "moderate")}


def test_ulcer_contraindication_does_not_join_the_renal_issue():
    ren = al("renal_dose_adjustment", "contraindicated", ["Ibuprofen"], "ren", rule_id="RENAL:ibuprofen")
    ckd = al("drug_disease_contraindication", "major", ["Ibuprofen"], "ckd", implicated_conditions=["CKD stage 4"], rule_id="c1")
    pud = al("drug_disease_contraindication", "major", ["Ibuprofen"], "pud", implicated_conditions=["Peptic ulcer disease"], rule_id="c2")
    out = finalize_alerts([ren, ckd, pud])
    assert len(out) == 2 and out[0].issue == "renal:ibuprofen" and len(out[0].covers) == 2 and out[1].issue is None


def test_two_drugs_have_two_renal_issues_and_lactation_is_not_pregnancy():
    out = finalize_alerts([al("renal_dose_adjustment", "contraindicated", ["Metformin"], "m", rule_id="RENAL:metformin"),
                           al("renal_dose_adjustment", "contraindicated", ["Naproxen"], "n", rule_id="RENAL:naproxen"),
                           al("pregnancy_lactation_risk", "major", ["Lisinopril"], "p", issue="pregnancy"),
                           al("pregnancy_lactation_risk", "major", ["Lisinopril"], "l")])
    assert len(out) == 4


def test_high_alert_flag_is_shown_inside_an_action_required_alert_only():
    flag = lambda: al("high_alert_medication", "minor", ["Warfarin"], "ISMP high-alert medication: Warfarin", action=False)
    act = al("drug_drug_interaction", "major", ["Warfarin", "Amiodarone"], "x", rule_id="1")
    out = finalize_alerts([flag(), act])
    assert len(out) == 1 and [c.kind for c in out[0].covers] == ["high_alert"] and "ISMP high-alert" in out[0].message
    note = al("drug_drug_interaction", "moderate", ["Warfarin", "Amiodarone"], "x", action=False)
    assert len(finalize_alerts([flag(), note])) == 2
    ctrl = al("high_alert_medication", "minor", ["Tramadol"], "Controlled substance: Tramadol", action=False)
    assert len(finalize_alerts([ctrl, al("maximum_dose_exceeded", "major", ["Tramadol"], "y")])) == 2


def test_no_severe_finding_is_lost(orch):
    r = orch.process_document(NOTE_71F)
    assert all(a.severity.value != "major" or a.issue for a in r.safety_alerts)
    m = NormalizedMedication(raw_text="x", generic_name="Warfarin", rxnorm_cui="1")
    parts = [al("drug_drug_interaction", s, ["Warfarin", d], s + d, rule_id=s + d)
             for s, d in (("contraindicated", "Aspirin"), ("major", "Ibuprofen"), ("moderate", "Clopidogrel"))]
    m.alerts = list(parts)
    out = finalize_alerts(parts, [m])
    assert out[0].severity.value == "contraindicated" and [c.severity.value for c in out[0].covers] == ["contraindicated", "major", "moderate"]
    assert m.alerts == out
