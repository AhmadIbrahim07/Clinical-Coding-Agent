"""
Phase F2: CSV export (BR-043) and a printable HTML review report (FSD M9 (c)).

- Every row says whether a human has approved the document yet (BR-030): exports made before
  approval are marked pending_review.
- CSV cells that a spreadsheet would run as a formula are neutralised (OWASP CSV injection).
- The report escapes all document text and carries no script; the disclaimer and versions are on it.
"""
import csv
import io
import uuid

from src.exports.tabular import csv_safe
from tests.helpers import auth_client

NOTE = ("Diagnosis: Type 2 diabetes mellitus; Essential hypertension\n"
        "Rx:\nTab Metformin 500 mg BD x 30 days\nTab Amlodipine 5 mg OD\n")


def _doc(c, text=NOTE):
    r = c.post("/v1/documents", json={"text": text + f"Ref {uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    return r.json()["document_id"]


def _rows(resp):
    assert resp.status_code == 200, resp.text
    return list(csv.DictReader(io.StringIO(resp.text.lstrip("\ufeff"))))


def test_csv_safe_neutralises_formulas():
    for bad in ("=1+1", "+SUM(A1)", "-2+3", "@cmd", "\t=x", "\r=x"):
        assert csv_safe(bad).startswith("'")
    assert csv_safe("Metformin 500 mg") == "Metformin 500 mg"
    assert csv_safe(None) == "" and csv_safe(0.91) == "0.91"


def test_document_csv_has_diagnoses_medications_and_alerts():
    c = auth_client()
    did = _doc(c)
    r = c.get(f"/v1/documents/{did}/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = _rows(r)
    kinds = {row["item_type"] for row in rows}
    assert {"diagnosis", "medication"} <= kinds
    dx = [row for row in rows if row["item_type"] == "diagnosis" and row["code"].startswith("E11")]
    assert dx and dx[0]["code_system"] == "ICD-10-CM" and dx[0]["assertion"] == "present"
    med = [row for row in rows if row["item_type"] == "medication" and row["text"].lower() == "metformin"]
    assert med and med[0]["rxnorm"] and med[0]["frequency"] == "BD"
    assert all(row["review_status"] == "pending_review" for row in rows)
    assert all(row["document_id"] == did for row in rows)


def test_csv_marks_reviewed_documents():
    c = auth_client()
    did = _doc(c, "Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD\n")
    result = c.get(f"/v1/documents/{did}/result").json()
    reasons = {a["id"]: {"reason_code": "monitoring_in_place", "justification": "checked"}
               for a in result["safety_alerts"] if a["severity"] in ("contraindicated", "major")}
    assert c.post(f"/v1/documents/{did}/review", json={"action": "accept", "override_reasons": reasons}).status_code == 200
    rows = _rows(c.get(f"/v1/documents/{did}/export.csv"))
    assert rows and all(row["review_status"] == "accept" for row in rows)


def test_tenant_csv_export_is_role_and_tenant_scoped():
    c = auth_client()
    did = _doc(c)
    coder = auth_client(roles=("coder",))
    rows = _rows(coder.get("/v1/exports/results.csv"))
    assert did in {row["document_id"] for row in rows}
    other = auth_client(roles=("coder",), tenant="tenant_other_f2")
    assert did not in {row["document_id"] for row in _rows(other.get("/v1/exports/results.csv"))}
    assert auth_client(roles=("doctor",)).get("/v1/exports/results.csv").status_code == 403


def test_html_report_is_escaped_and_complete():
    c = auth_client()
    did = _doc(c, "Diagnosis: Essential hypertension <script>alert(1)</script>\nRx:\nTab Amlodipine 5 mg OD\n")
    r = c.get(f"/v1/documents/{did}/report")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    assert "<script" not in html.lower()
    assert "Decision support only" in html or "Clinical Decision Support only" in html
    assert "Amlodipine" in html and "Pending review" in html
    assert "ICD-10-CM" in html                                      # versions block


def test_exports_are_audited():
    c = auth_client()
    did = _doc(c)
    c.get(f"/v1/documents/{did}/report")
    c.get(f"/v1/documents/{did}/export.csv")
    audit = auth_client(roles=("auditor",)).get("/v1/audit/logs?limit=200").json()["recent_entries"]
    events = {(e.get("event_type"), e.get("document_id")) for e in audit}
    assert ("REPORT_EXPORTED", did) in events and ("CSV_EXPORTED", did) in events
