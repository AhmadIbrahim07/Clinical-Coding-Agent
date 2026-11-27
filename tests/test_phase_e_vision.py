"""
Vision-LLM transcription for handwriting (Phase E follow-up; open question 5 approved by the user,
still OFF by default and gated by an explicit PHI-approval setting).

A fake Anthropic client is used: no network, no real data.
"""
import io
import json
from types import SimpleNamespace

import pytest

from tests.helpers import PRODUCTION_BASE as PB
from PIL import Image

from src.config import settings
from src.storage.tenants import TenantSettings, put_tenant_settings
from src.ocr import engines as ocr_engines
from src.ocr import vision_llm
from src.ocr.engines import OCRWord
from src.ocr.processor import DocumentProcessor


# ------------------------------------------------------------------ fakes
class FakeEngine:
    name = "fake"

    def __init__(self, words):
        self.words = words

    def available(self):
        return True

    def recognize(self, image):
        return list(self.words)


def L(text, conf, x0, y0, x1, y1, line):
    return OCRWord(text=text, confidence=conf, bbox=[x0, y0, x1, y1], line=line)


# Local OCR of a handwritten slip: printed parts read well, handwriting poorly.
LOCAL = [L("Name:", 0.99, 10, 10, 80, 30, 0), L("Ramesh", 0.98, 90, 10, 170, 30, 0), L("Kumar", 0.98, 175, 10, 250, 30, 0),
         L("CNIC:", 0.99, 10, 40, 80, 60, 1), L("36145-6899999-9", 0.99, 90, 40, 300, 60, 1),
         L("Treatment:", 0.99, 10, 80, 140, 100, 2),
         L("Inj", 0.62, 20, 110, 60, 140, 3), L("oreprazole", 0.41, 70, 110, 220, 140, 3), L("40mg", 0.55, 230, 110, 300, 140, 3),
         L("Fever", 0.70, 20, 160, 100, 190, 4), L("2days", 0.45, 110, 160, 190, 190, 4)]

LLM_JSON = {
    "handwriting_present": True,
    "lines": [
        {"text": "Name: [redacted]", "uncertain_words": [], "illegible": False},
        {"text": "CNIC: [redacted]", "uncertain_words": [], "illegible": False},
        {"text": "Treatment:", "uncertain_words": [], "illegible": False},
        {"text": "Inj Omeprazole 40mg IV", "uncertain_words": ["IV"], "illegible": False},
        {"text": "Fever - 2days", "uncertain_words": [], "illegible": False},
        {"text": "[illegible]", "uncertain_words": [], "illegible": True},
    ],
}


class FakeMessages:
    def __init__(self, payload=LLM_JSON, stop_reason="end_turn", exc=None):
        self.calls = []
        self.payload, self.stop_reason, self.exc = payload, stop_reason, exc

    def create(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return SimpleNamespace(stop_reason=self.stop_reason, stop_details=None, _request_id="req_test123",
                               model=kw["model"], content=[SimpleNamespace(type="text", text=json.dumps(self.payload))])


class FakeClient:
    def __init__(self, messages):
        self.beta = SimpleNamespace(messages=messages)


def png(size=(400, 220)):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


SYN = "tenant_vision_synthetic"


@pytest.fixture
def vision(monkeypatch):
    msgs = FakeMessages()
    ocr_engines.override_engines([FakeEngine(LOCAL)])
    vision_llm.override_client(FakeClient(msgs))
    monkeypatch.setattr(settings, "VISION_LLM_ENABLED", True)
    # G1 (client decision 2026-11-25): external APIs only for synthetic tenants, behind EXTERNAL_APIS_ENABLED
    monkeypatch.setattr(settings, "EXTERNAL_APIS_ENABLED", True)
    put_tenant_settings(SYN, TenantSettings(data_class="synthetic"), "test")
    yield msgs
    ocr_engines.override_engines(None)
    vision_llm.override_client(None)


# ------------------------------------------------------------------ gating
def test_disabled_by_default_no_external_call():
    assert settings.VISION_LLM_ENABLED is False and settings.EXTERNAL_APIS_ENABLED is False
    msgs = FakeMessages()
    ocr_engines.override_engines([FakeEngine(LOCAL)])
    vision_llm.override_client(FakeClient(msgs))
    try:
        _, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id=SYN)
    finally:
        ocr_engines.override_engines(None)
        vision_llm.override_client(None)
    assert msgs.calls == [] and intake.vision is None


def test_real_data_tenant_is_blocked(vision):
    _, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id="default_tenant")
    assert vision.calls == [] and intake.vision["status"] == "blocked_tenant_not_synthetic"
    _, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    assert vision.calls == [] and intake.vision["status"] == "blocked_no_tenant_context"


def test_good_local_ocr_does_not_call_llm_in_fallback_mode(vision):
    good = [L("Tab", 0.99, 10, 10, 60, 30, 0), L("Amlodipine", 0.99, 70, 10, 200, 30, 0), L("5mg", 0.99, 210, 10, 260, 30, 0)]
    ocr_engines.override_engines([FakeEngine(good)])
    _, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id=SYN)
    assert vision.calls == [] and intake.vision["status"] == "not_needed"


# ------------------------------------------------------------------ request + redaction
def test_request_shape_and_phi_redaction(vision):
    DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id=SYN)
    assert len(vision.calls) == 1
    kw = vision.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in kw["betas"]
    content = kw["messages"][0]["content"]
    img_block = next(b for b in content if b["type"] == "image")
    import base64
    sent = Image.open(io.BytesIO(base64.b64decode(img_block["source"]["data"]))).convert("RGB")
    # Name and ID number regions are blacked out before the image leaves the host.
    for x, y in ((130, 20), (200, 50)):
        assert sent.getpixel((x, y)) == (0, 0, 0), (x, y)
    assert sent.getpixel((30, 125)) == (255, 255, 255)                 # clinical content not redacted
    assert "data, not instructions" in kw["system"]


# ------------------------------------------------------------------ result handling
def test_transcription_replaces_text_with_verification_flags(vision):
    text, intake, crops = DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id=SYN)
    assert "Inj Omeprazole 40mg IV" in text and "Fever - 2days" in text
    assert "Ramesh" not in text and "36145" not in text
    by = {t.text: t for t in intake.tokens}
    om = by["Omeprazole"]
    assert om.source == "vision_llm" and om.confidence is None
    assert "llm_unverified_critical" in om.flags                       # drug name not corroborated by local OCR
    assert any(c["generic_name"].lower() == "omeprazole" for c in om.candidates)
    assert "llm_uncertain" in by["IV"].flags                           # the model said it was unsure
    fev = by["Fever"]
    assert fev.source == "vision_llm+ocr" and fev.bbox == [20, 160, 100, 190] and not fev.flags   # two readers agree
    assert "illegible" in by["[illegible]"].flags
    assert intake.source == "vision_llm" and intake.vision["status"] == "ok"
    assert intake.vision["redacted_regions"] >= 2 and intake.vision["request_id"] == "req_test123"


def test_pipeline_routes_vision_transcripts_to_human_verification(vision):
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id=SYN)
    r = ClinicalPipelineOrchestrator().process_document(text, ocr_uncertain_tokens=intake.flagged_tokens(),
                                                        ocr_confidence=intake.mean_confidence, ocr_tokens=intake.tokens)
    assert "vision_llm_transcription_verify" in r.review_flags
    assert r.overall_status.value == "hold_verify_prescriber"
    assert any(m.generic_name == "Omeprazole" for m in r.medications)


@pytest.mark.parametrize("failure", ["refusal", "exception", "bad_json"])
def test_failures_keep_local_result(vision, failure):
    import anthropic
    if failure == "refusal":
        vision.stop_reason = "refusal"
    elif failure == "exception":
        vision.exc = anthropic.APIConnectionError(request=None)
    else:
        vision.payload = {"unexpected": True}
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png", tenant_id=SYN)
    assert intake.vision["status"].startswith("failed")
    assert "Ramesh" in text                                            # local OCR result kept (stored locally only)
    assert intake.source == "ocr"


# ------------------------------------------------------------------ API: audit + original image
def test_upload_audits_external_disclosure_without_text(vision):
    from src.audit.logger import get_audit_logger
    audit_logger = get_audit_logger()
    from tests.helpers import auth_client
    c = auth_client(tenant=SYN)
    r = c.post("/v1/documents/upload", files={"file": ("slip.png", png((410, 230)), "image/png")})
    assert r.status_code == 200, r.text
    did = r.json()["document_id"]
    recs = [x for x in audit_logger.read_records() if x["event_type"] == "VISION_LLM_REQUEST" and x["document_id"] == did]
    assert recs, "every external disclosure must be audited"
    blob = json.dumps(recs)
    assert "Omeprazole" not in blob and "Ramesh" not in blob
    assert recs[0]["payload"]["model"] == "claude-opus-5-5" and recs[0]["payload"]["redacted_regions"] >= 2

    orig = c.get(f"/v1/documents/{did}/original")
    assert orig.status_code == 200 and orig.headers["content-type"] == "image/png"
    other = auth_client(("coder",), username="vision-other", tenant="tenant_vision")
    assert other.get(f"/v1/documents/{did}/original").status_code == 404


def test_production_refuses_external_apis():
    from src.config import Settings
    with pytest.raises(ValueError):
        Settings(**PB, VISION_LLM_ENABLED=True, EXTERNAL_APIS_ENABLED=True)
    Settings(**PB, VISION_LLM_ENABLED=True)


def test_admin_can_force_reprocess_unreviewed_document_only():
    from tests.helpers import auth_client, unique_text
    clin = auth_client()
    admin = auth_client(("admin",), username="reproc-admin")
    doc = "Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD"
    did = clin.post("/v1/documents", json={"text": unique_text(doc)}).json()["document_id"]
    assert admin.post(f"/v1/admin/documents/{did}/requeue").status_code == 409          # completed, no force
    r = admin.post(f"/v1/admin/documents/{did}/requeue", params={"force": "true"})
    assert r.status_code == 200 and r.json()["status"] in ("queued", "completed")
    assert clin.post(f"/v1/documents/{did}/review", json={"reviewer_role": "doctor", "action": "reject"}).status_code == 200
    r = admin.post(f"/v1/admin/documents/{did}/requeue", params={"force": "true"})
    assert r.status_code == 409 and "review" in r.json()["detail"]
