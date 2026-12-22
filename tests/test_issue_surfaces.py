"""Lab-aware alerts through /safety/check, CDS Hooks, FHIR, the review audit entry and the UI (Phase 2, ADR 0007)."""
import json
from pathlib import Path

import pytest

from src.cds_hooks.service import CDSHookRequest, CDSHooksEngine
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.fhir import build_fhir_bundle, build_observations
from tests.test_issue_alerts import NOTE_71F

MEDS = ["Tab Lisinopril 10 mg OD", "Tab Spironolactone 25 mg OD", "Tab Potassium chloride 600 mg BD"]


@pytest.fixture(scope="module")
def result():
    return ClinicalPipelineOrchestrator().process_document(NOTE_71F)


def test_safety_check_reads_lab_lines_and_gives_one_alert_per_issue():
    from tests.helpers import auth_client
    r = auth_client().post("/v1/safety/check", json={"medications": MEDS, "egfr": 22, "labs": ["K+ 5.4 mmol/L"]})
    assert r.status_code == 200, r.text
    alerts = r.json()["alerts"]
    assert alerts[0]["issue"] == "hyperkalaemia" and "5.4" in alerts[0]["title"] and len(alerts[0]["covers"]) >= 3
    assert sum(a["issue"] == "hyperkalaemia" for a in alerts) == 1


def test_cds_hooks_shows_one_card_with_the_covered_findings():
    cards = CDSHooksEngine().evaluate_hook(CDSHookRequest(hook="order-select", hookInstance="1", context={
        "labs": ["K+ 5.4 mmol/L"], "egfr": 22,
        "draftOrders": {"entry": [{"resource": {"resourceType": "MedicationRequest", "medicationCodeableConcept": {"text": m}}} for m in MEDS]}}))
    assert "5.4" in cards[0].summary and cards[0].indicator == "critical"
    assert "Covered findings" in cards[0].detail and sum("Hyperkalaemia Risk" in c.summary for c in cards) == 1


def test_fhir_detected_issue_lists_the_covered_findings(result):
    issues = [e["resource"] for e in build_fhir_bundle(result)["entry"] if e["resource"]["resourceType"] == "DetectedIssue"]
    first = next(i for i in issues if "5.4" in i["code"]["coding"][0]["display"])
    assert "Covered findings" in first["detail"] and "drug_drug_interaction" in first["detail"]


def test_no_condition_is_exported_from_a_lab_value(result):
    conditions = [e["resource"] for e in build_fhir_bundle(result)["entry"] if e["resource"]["resourceType"] == "Condition"]
    assert "hyperkal" not in json.dumps(conditions).lower()


def test_an_inferred_unit_is_not_exported_silently():
    v = {"creatinine": 1.8, "creatinine_unit": "mg/dl", "hba1c": 7.5, "units_inferred": ["creatinine", "hba1c"]}
    obs = [o["resource"] for o in build_observations(v, "p", "e", "d", None)]
    assert len(obs) == 1 and "inferred" in obs[0]["note"][0]["text"]        # creatinine without a written unit: as before, not exported


def test_the_review_audit_entry_names_every_rule_an_override_covers(result):
    from src.api.routes import covered_rules
    first = result.safety_alerts[0]
    got = covered_rules([first])[first.id]
    assert {"alert_type": "drug_lab_risk", "severity": "major", "rule_id": "LAB-K", "kind": "issue"} in got
    assert "5.4" not in json.dumps(got) and "K+" not in json.dumps(got)      # rule ids only, no patient values


def test_the_ui_keeps_the_server_order_and_shows_covers_and_inferred_units():
    js = Path("frontend/app.js").read_text(encoding="utf-8")
    body = js[js.index("function renderAlerts(result)"):js.index("function renderDocumentFlags")]
    assert ".sort(" not in body and "a.covers" in body and "lab_evidence" in body
    assert "unit inferred" in js
