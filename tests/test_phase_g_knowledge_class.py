"""
Phase G3: knowledge-base class (client decision 2026-11-25: "open sources for development, flagged
non-clinical; licensed knowledge base chosen by client for production").

- KNOWLEDGE_BASE_CLASS is "development" until a licensed product is configured. Every result then
  says so (versions + knowledge_base_notice) and so do the exports: UI banner, CSV column, report
  banner, FHIR meta tag + Provenance note.
- Production refuses to start without KNOWLEDGE_BASE_CLASS="licensed" and a KNOWLEDGE_BASE_NAME.
- The notice does not change routing (development work still needs quick-approval flows).
"""
import base64
import uuid

import pytest

from tests.helpers import PRODUCTION_BASE as PB

from src.config import Settings, settings
from tests.helpers import auth_client


def _doc(c):
    r = c.post("/v1/documents", json={"text": f"Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD\nRef {uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    return r.json()


def test_results_carry_the_development_notice():
    c = auth_client()
    body = _doc(c)
    res = body["result"]
    assert settings.KNOWLEDGE_BASE_CLASS == "development"
    assert res["versions"]["knowledge_base"].startswith("development")
    assert "NOT FOR CLINICAL USE" in res["knowledge_base_notice"]
    did = body["document_id"]
    assert "NOT FOR CLINICAL USE" in c.get(f"/v1/documents/{did}/report").text
    assert "knowledge_base" in c.get(f"/v1/documents/{did}/export.csv").text.splitlines()[0]
    bundle = c.get(f"/v1/documents/{did}/fhir").json()
    assert any(t.get("code") == "development-knowledge-base" for t in bundle.get("meta", {}).get("tag", []))


def test_licensed_class_has_no_notice(monkeypatch):
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "licensed")
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_NAME", "ExampleKB 2027.1")
    res = _doc(auth_client())["result"]
    assert res["versions"]["knowledge_base"] == "licensed: ExampleKB 2027.1" and res["knowledge_base_notice"] is None


def test_production_needs_a_named_licensed_knowledge_base():
    base = {k: v for k, v in PB.items() if not k.startswith("KNOWLEDGE_BASE")}
    with pytest.raises(ValueError):
        Settings(**base)                                                   # development class
    with pytest.raises(ValueError):
        Settings(**base, KNOWLEDGE_BASE_CLASS="licensed")                  # no name
    Settings(**base, KNOWLEDGE_BASE_CLASS="licensed", KNOWLEDGE_BASE_NAME="ExampleKB 2027.1")


def test_ui_shows_the_notice():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "frontend" / "app.js").read_text(encoding="utf-8")
    assert "knowledge_base_notice" in js
