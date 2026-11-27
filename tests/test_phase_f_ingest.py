"""
Phase F1: structured inputs (BR-001, BR-040, FR-101): HL7 v2 (ORU / MDM / ORM / RDE), FHIR R4
DocumentReference / Bundle (JSON) and DOCX. Every message here is synthetic.

Structured inputs are rendered into a plain clinical note that goes through the normal pipeline,
so evidence spans, assertions and safety checks work unchanged. Identifiers (MRN, encounter,
date of service) go to the document record; names and dates of birth never enter the text
(only the derived age does).
"""
import base64
import io
import json
import uuid
import zipfile

import pytest

from src.ingest.formats import IngestError, convert, sniff_structured
from src.ocr.processor import sniff_file_type
from tests.helpers import auth_client


def hl7(*segments: str) -> bytes:
    return "\r".join(segments).encode("utf-8")


def _pv1(visit: str = "ENC-77", admit: str = "20261101") -> str:
    f = ["PV1", "1", "O"] + [""] * 50
    f[19], f[44] = visit, admit
    return "|".join(f[:45])


MSH_ORU = "MSH|^~\\&|EHR|CLINIC|CDS|HOSP|20261101093000||ORU^R01|MSG{u}|P|2.5.1"
PID = "PID|1||MRN12345^^^CLINIC^MR||Doe^Jane||19580312|F"


def oru(note: str, extra=()) -> bytes:
    u = uuid.uuid4().hex[:6]
    return hl7(MSH_ORU.format(u=u), PID, _pv1(), "OBR|1||ORD1|11506-3^Progress note^LN|||20261101090000",
               f"OBX|1|FT|11506-3^Progress note^LN||{note}||||||F", *extra)


# ------------------------------------------------------------------ detection
def test_detects_structured_formats_by_content():
    assert sniff_file_type(oru("x")) == "hl7v2"
    assert sniff_file_type(b"\x0b" + oru("x") + b"\x1c\r") == "hl7v2"                     # MLLP framing
    assert sniff_file_type(json.dumps({"resourceType": "DocumentReference"}).encode()) == "fhir"
    assert sniff_file_type(json.dumps({"resourceType": "Bundle"}).encode()) == "fhir"
    assert sniff_file_type(b'{"just": "json"}') == "text"
    assert sniff_file_type(docx(["Diagnosis: Asthma"])) == "docx"
    assert sniff_file_type(docx(["x"], macro=True)) is None                                # .docm with macros refused
    assert sniff_file_type(b"PK\x03\x04garbage") is None


# ------------------------------------------------------------------ HL7 v2
def test_hl7_oru_renders_note_demographics_and_identifiers():
    msg = oru("Diagnosis: Type 2 diabetes mellitus\\.br\\Rx:\\.br\\Tab Metformin 500 mg BD x 30 days",
              extra=["OBX|2|NM|29463-7^Body weight^LN||70|kg^kilogram^UCUM|||||F"])
    doc = convert("hl7v2", msg)
    assert "Diagnosis: Type 2 diabetes mellitus\nRx:\nTab Metformin 500 mg BD x 30 days" in doc.text
    assert "Age: 68 years" in doc.text and "Sex: Female" in doc.text
    assert "Body weight: 70 kg" in doc.text
    assert doc.metadata["patient_ref"] == "MRN12345" and doc.metadata["encounter_ref"] == "ENC-77"
    assert doc.metadata["date_of_service"] == "2026-11-01" and doc.metadata["message_type"] == "ORU^R01"
    for phi in ("Doe", "Jane", "1958", "19580312"):                                        # no name / DOB in text
        assert phi not in doc.text


def test_hl7_escape_sequences():
    doc = convert("hl7v2", oru("BP 140\\F\\90 \\T\\ pulse 80\\.br\\line two \\S\\ caret"))
    assert "BP 140|90 & pulse 80\nline two ^ caret" in doc.text


def test_hl7_orm_pharmacy_order_with_diagnosis_and_allergy():
    u = uuid.uuid4().hex[:6]
    msg = hl7(f"MSH|^~\\&|EHR|CLINIC|CDS|HOSP|20261102||ORM^O01|M{u}|P|2.5", PID, _pv1(admit="20261102"),
              "ORC|NW|ORD9|||||^TID",
              "RXO|723^Amoxicillin^RXNORM|500||mg^milligram^UCUM",
              "RXR|PO^oral^HL70162",
              "DG1|1||J02.9^Acute pharyngitis^I10",
              "AL1|1|DA|^Sulfa drugs")
    doc = convert("hl7v2", msg)
    assert "Diagnosis:\nAcute pharyngitis" in doc.text
    assert "Allergies: Sulfa drugs" in doc.text
    assert "Rx:\nAmoxicillin 500 mg oral TID" in doc.text
    assert doc.metadata["date_of_service"] == "2026-11-02"


def test_hl7_without_clinical_content_is_refused():
    with pytest.raises(IngestError) as e:
        convert("hl7v2", hl7("MSH|^~\\&|A|B|C|D|20261101||ADT^A01|X1|P|2.5", PID, _pv1()))
    assert e.value.code == "no_clinical_text"


def test_hl7_needs_msh_header():
    with pytest.raises(IngestError) as e:
        convert("hl7v2", b"PID|1||X")
    assert e.value.code == "malformed_message"


# ------------------------------------------------------------------ FHIR R4
def docref(text: str, **extra) -> dict:
    d = {"resourceType": "DocumentReference", "status": "current",
         "subject": {"reference": "Patient/p-9"}, "date": "2026-10-30T10:00:00Z",
         "context": {"encounter": [{"reference": "Encounter/e-4"}], "period": {"start": "2026-10-29"}},
         "content": [{"attachment": {"contentType": "text/plain; charset=utf-8",
                                     "data": base64.b64encode(text.encode()).decode()}}]}
    d.update(extra)
    return d


def test_fhir_document_reference():
    doc = convert("fhir", json.dumps(docref("Diagnosis: Asthma\nRx:\nSalbutamol inhaler 100 mcg PRN")).encode())
    assert doc.text.startswith("Diagnosis: Asthma")
    assert doc.metadata == {"patient_ref": "Patient/p-9", "encounter_ref": "Encounter/e-4",
                            "date_of_service": "2026-10-29", "message_type": "DocumentReference"}


def test_fhir_attachment_url_is_never_fetched():
    d = docref("x")
    d["content"] = [{"attachment": {"contentType": "text/plain", "url": "http://169.254.169.254/latest"}}]
    with pytest.raises(IngestError) as e:
        convert("fhir", json.dumps(d).encode())
    assert e.value.code == "attachment_not_inline"


def test_fhir_bundle_with_patient_and_composition():
    bundle = {"resourceType": "Bundle", "type": "document", "entry": [
        {"resource": {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "2020-05-01",
                      "name": [{"family": "Roe", "given": ["Rick"]}]}},
        {"resource": {"resourceType": "Composition", "date": "2026-11-03", "subject": {"reference": "Patient/p1"},
                      "section": [{"title": "Diagnosis", "text": {"div": "<div xmlns=\"http://www.w3.org/1999/xhtml\">"
                                                                         "<p>Acute otitis media</p></div>"}},
                                  {"title": "Medications", "text": {"div": "<div><p>Amoxicillin 250 mg TDS</p>"
                                                                           "<script>alert(1)</script></div>"}}]}}]}
    doc = convert("fhir", json.dumps(bundle).encode())
    assert "Age: 6 years" in doc.text and "Sex: Male" in doc.text
    assert "Diagnosis:\nAcute otitis media" in doc.text and "Medications:\nAmoxicillin 250 mg TDS" in doc.text
    assert "Roe" not in doc.text and "alert(1)" not in doc.text
    assert doc.metadata["date_of_service"] == "2026-11-03" and doc.metadata["patient_ref"] == "Patient/p1"


def test_fhir_bundle_with_two_documents_is_refused():
    b = {"resourceType": "Bundle", "type": "collection",
         "entry": [{"resource": docref("a")}, {"resource": docref("b")}]}
    with pytest.raises(IngestError) as e:
        convert("fhir", json.dumps(b).encode())
    assert e.value.code == "multiple_documents"


def test_unsupported_fhir_resource():
    with pytest.raises(IngestError) as e:
        convert("fhir", json.dumps({"resourceType": "Observation"}).encode())
    assert e.value.code == "unsupported_fhir_resource"


# ------------------------------------------------------------------ DOCX
def docx(paragraphs, table=None, macro=False) -> bytes:
    from docx import Document
    d = Document()
    for p in paragraphs:
        d.add_paragraph(p)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for i, row in enumerate(table):
            for j, cell in enumerate(row):
                t.cell(i, j).text = cell
    buf = io.BytesIO()
    d.save(buf)
    if not macro:
        return buf.getvalue()
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("word/vbaProject.bin", b"\x00macro")
    return out.getvalue()


def test_docx_paragraphs_and_tables_in_order():
    data = docx(["Diagnosis: Essential hypertension", "Rx:"], table=[["Tab Amlodipine", "5 mg", "OD"]])
    doc = convert("docx", data)
    assert doc.text.splitlines()[:3] == ["Diagnosis: Essential hypertension", "Rx:", "Tab Amlodipine 5 mg OD"]
    assert sniff_structured(data) == "docx"


def test_docx_zip_bomb_is_refused(monkeypatch):
    import src.ingest.formats as f
    monkeypatch.setattr(f, "MAX_UNCOMPRESSED_BYTES", 1000)
    with pytest.raises(IngestError) as e:
        convert("docx", docx(["x" * 5000]))
    assert e.value.code == "too_large"


# ------------------------------------------------------------------ end to end
def test_upload_hl7_runs_pipeline_and_sets_identifiers():
    c = auth_client()
    msg = oru("Diagnosis: Type 2 diabetes mellitus\\.br\\Rx:\\.br\\Tab Metformin 500 mg BD x 30 days")
    r = c.post("/v1/documents/upload", files={"file": ("msg.hl7", msg, "application/hl7-v2")})
    assert r.status_code == 200, r.text
    body = r.json()
    res = body["result"]
    assert body["intake_metadata"]["source"] == "hl7v2"
    assert any(d["codes"] and d["codes"][0]["code"].startswith("E11") for d in res["diagnoses"])
    assert res["medications"][0]["generic_name"].lower() == "metformin"
    assert res["patient_id"] == "MRN12345" and res["encounter_id"] == "ENC-77"
    assert "Age: 68 years" in res["raw_text"]


def test_pasted_hl7_text_is_recognised():
    c = auth_client()
    text = oru("Diagnosis: Essential hypertension\\.br\\Rx:\\.br\\Tab Amlodipine 5 mg OD").decode()
    r = c.post("/v1/documents", json={"text": text})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["raw_text"].startswith("Age: 68 years")


def test_upload_unsupported_fhir_is_stored_not_processed():
    c = auth_client()
    r = c.post("/v1/documents/upload", files={"file": ("o.json", json.dumps(
        {"resourceType": "Observation", "id": uuid.uuid4().hex}).encode(), "application/fhir+json")})
    assert r.status_code == 422
    assert r.json()["detail"]["status"] == "unsupported_fhir_resource"


def test_batch_import_folder(tmp_path):
    from src.ingest.batch import import_folder
    (tmp_path / "a.hl7").write_bytes(oru("Diagnosis: Asthma"))
    (tmp_path / "b.txt").write_text(f"Diagnosis: Migraine {uuid.uuid4().hex}", encoding="utf-8")
    (tmp_path / "c.exe").write_bytes(b"MZ\x90\x00binary")
    report = import_folder(tmp_path, tenant_id="default_tenant", submitted_by="batch-test", process=True)
    by = {r["file"]: r for r in report}
    assert by["a.hl7"]["status"] == "completed" and by["b.txt"]["status"] == "completed"
    assert by["c.exe"]["status"] == "rejected_unsupported_type"
