"""Regression tests from the 24 Nov 2026 review. They FAIL on the old code; make them pass."""
import json
import threading
import tempfile
from pathlib import Path

import pytest

from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.fhir import build_fhir_bundle
from src.nlp.med_parser import MedicationParser
from src.audit.logger import AuditLogger


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


# A1 negation / history inside the line
@pytest.mark.parametrize("line,expected", [
    ("No pneumonia", "absent"),
    ("Rule out TB", "possible"),
    ("h/o diabetes", "historical"),
])
def test_assertion_inside_line(orch, line, expected):
    r = orch.process_document(f"Diagnosis:\n{line}\nRx:\nTab Amlodipine 5mg OD")
    d = r.diagnoses[0]
    assert d.assertion.value == expected
    if expected in ("absent", "historical"):
        assert not d.codes or d.status.value != "confirmed"


def test_compound_negation_split(orch):
    r = orch.process_document("Diagnosis: no diabetes and no hypertension\nRx:\nTab Lisinopril 10mg OD")
    assert all(d.assertion.value == "absent" for d in r.diagnoses)
    assert not any(c.code.startswith(("E11", "I10")) for d in r.diagnoses for c in d.codes)


# A2 FHIR must not export negated/historical as active
def test_fhir_excludes_negated_and_historical(orch):
    r = orch.process_document("Diagnosis:\nNo pneumonia\nh/o diabetes\nHypertension\nRx:\nTab Amlodipine 5mg OD")
    b = build_fhir_bundle(r)
    conds = [e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Condition"]
    texts = [c["code"]["text"].lower() for c in conds]
    assert "no pneumonia" not in texts
    for c in conds:
        if "diabetes" in c["code"]["text"].lower():
            assert c["clinicalStatus"]["coding"][0]["code"] != "active"


# A3 allergy outside header
def test_free_text_allergy_triggers_alert(orch):
    r = orch.process_document("Allergic to penicillin.\nDiagnosis: UTI\nRx:\nCap Amoxicillin 500mg TDS x 5d")
    assert any(a.severity.value == "contraindicated" for a in r.safety_alerts)


def test_multiple_allergens_split(orch):
    r = orch.process_document("Allergies: Penicillin and sulfa\nDiagnosis: UTI\nRx:\nCap Amoxicillin 500mg TDS")
    assert len(r.allergies) == 2


# A4 gram dose over max
def test_gram_dose_max_check(orch):
    r = orch.process_document("Diagnosis: Pain\nRx:\nTab Paracetamol 5 g TDS")
    assert any(a.alert_type.value == "maximum_dose_exceeded" for a in r.safety_alerts)


# A5 missing frequency must not default
@pytest.mark.parametrize("line", ["Tab Lisinopril 10 mg", "Tab Metformin 500mg 1-0-1"])
def test_missing_or_schedule_frequency(line):
    m = MedicationParser().parse_line(line)
    if "1-0-1" in line:
        assert m.frequency_standardized == "Twice daily"
    else:
        assert m.frequency is None


def test_missing_frequency_routes_to_hold(orch):
    r = orch.process_document("Diagnosis: Hypertension\nRx:\nTab Lisinopril 10 mg")
    assert r.overall_status.value == "hold_verify_prescriber"


# A6 trailing digit kept
def test_trailing_digit_kept(orch):
    r = orch.process_document("Diagnosis:\nCKD stage 3\nRx:\nTab Amlodipine 5mg OD")
    assert r.diagnoses[0].documented_text.endswith("3")


# A7 word boundaries
def test_dm_substring_does_not_suppress_inference(orch):
    r = orch.process_document("Diagnosis:\nPatient admitted for review\nRx:\nTab Metformin 500mg BD")
    assert any(d.status.value == "suggested_not_documented" for d in r.diagnoses)


# A8 audit integrity
def test_audit_detects_payload_tamper():
    d = Path(tempfile.mkdtemp())
    a = AuditLogger(d)
    for i in range(3):
        a.log_event("TEST", f"doc{i}", {"x": i})
    assert a.verify_integrity() is True
    f = d / "audit_chain.jsonl"
    lines = f.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["payload"]["x"] = 999
    lines[2] = json.dumps(rec)
    f.write_text("\n".join(lines) + "\n")
    assert a.verify_integrity() is False


def test_audit_concurrent_writes_keep_chain():
    d = Path(tempfile.mkdtemp())
    a = AuditLogger(d)
    ts = [threading.Thread(target=lambda i=i: [a.log_event("T", f"d{i}", {"n": j}) for j in range(20)]) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert a.verify_integrity() is True


# A9 unknown drug held; unknown indication not "unsupported"
def test_unknown_drug_held(orch):
    r = orch.process_document("Diagnosis: Hypertension\nRx:\nTab Xyzzorin 40mg BD")
    assert r.overall_status.value == "hold_verify_prescriber"


def test_uncatalogued_drug_indication_is_unknown(orch):
    r = orch.process_document("Diagnosis: Pneumonia\nRx:\nTab Azithromycin 500mg OD")
    assert r.medications[0].indication_check.value == "unknown"


# No eval in routes
def test_no_eval_in_routes():
    src = (Path(__file__).resolve().parent.parent / "src" / "api" / "routes.py").read_text()
    assert "eval(" not in src
