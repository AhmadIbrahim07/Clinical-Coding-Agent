"""
Phase I4-I6: pharmacist review of knowledge candidates and use of approved rules
(client decision 2026-11-26).

- Candidates are imported as `pending`. Only a user with the pharmacist role who is registered by
  an admin as a knowledge reviewer (name, US state, licence number) can approve or reject them.
  Every decision is audited. Values are validated per kind (ICD-10-CM prefixes against the loaded
  edition: closed set). A candidate with no proposed value cannot be approved without one.
- Re-import: unchanged evidence is a no-op; changed evidence on a decided rule creates a new pending
  version (the approved one stays active until the new one is decided, then it is superseded).
- A drug is "covered" when a pharmacist marks its review complete (no pending items left).
- development: approved rules apply on top of the development knowledge.
- pharmacist_reviewed: only approved rules apply. DDInter and unsigned curated files are off; an
  unsigned curated file and every drug without completed review are flagged, the document goes to
  mandatory review and only a pharmacist may accept it. Curated files can be signed off by hash;
  any change to the file voids the sign-off.
- Alerts from approved rules cite the source and the reviewing pharmacist.
"""
import json
import uuid

import pytest
from sqlalchemy import delete

from src.config import Settings, settings
from tests.helpers import PRODUCTION_BASE, auth_client


@pytest.fixture
def kb(monkeypatch):
    from src.knowledge import runtime, store
    from src.storage.db import KbCandidate, KbDrugCoverage, KbFileSignoff, KbReviewer, session
    with session() as s:
        for t in (KbCandidate, KbDrugCoverage, KbFileSignoff, KbReviewer):
            s.execute(delete(t))
        s.commit()
    runtime.invalidate()
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "development")
    yield store
    runtime.invalidate()


def _rx(name):
    from src.terminology.loader import get_rxnorm_catalog
    rec = get_rxnorm_catalog().lookup_exact(name)
    return rec["rxnorm_cui"] if len(rec.get("ingredient_rxcuis") or []) != 1 else rec["ingredient_rxcuis"][0]


def _ev(text="label sentence"):
    return [{"source": "FDA prescribing information (openFDA / DailyMed)", "section": "dosage_and_administration",
             "text": text, "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=s1", "version": "3 (2025-01-01)"}]


def _cand(kind, drug, subject, proposed, other=None, text="label sentence"):
    rx = _rx(drug)
    c = {"kind": kind, "drug_rxcui": rx, "drug_name": drug, "subject": subject, "context": {},
         "proposed": proposed, "options": [], "evidence": _ev(text), "note": None}
    if other:
        orx = _rx(other)
        lo, hi = sorted((rx, orx))
        c["subject"] = f"ddi:{lo}|{hi}"
        c["context"] = {"other_rxcui": orx, "other_name": other}
    return c


def _pharmacist(username="rph.lee", register=True):
    c = auth_client(("pharmacist",), username=username)
    if register:
        admin = auth_client(("admin",), username="kb-admin")
        r = admin.post("/v1/admin/knowledge/reviewers", json={
            "username": username, "full_name": "Pat Lee", "license_state": "CA", "license_number": "RPH12345"})
        assert r.status_code == 200, r.text
    return c


def _pending(c, **params):
    return c.get("/v1/knowledge/candidates", params={"status": "pending", **params}).json()["items"]


def _submit(text, client=None):
    c = client or auth_client()
    r = c.post("/v1/documents", json={"text": f"{text}\nRef {uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ import and review


def test_import_is_pending_and_idempotent(kb):
    cands = [_cand("max_daily_dose", "metformin", "max_daily_dose:oral",
                   {"max_daily_dose_mg": 2550.0, "route": "oral", "population": "adult"})]
    assert kb.import_candidates(cands, batch="b1") == {"new": 1, "updated": 0, "unchanged": 0, "new_version": 0}
    assert kb.import_candidates(cands, batch="b2") == {"new": 0, "updated": 0, "unchanged": 1, "new_version": 0}
    items = _pending(_pharmacist())
    assert len(items) == 1 and items[0]["status"] == "pending" and items[0]["evidence"][0]["text"] == "label sentence"


def test_only_registered_pharmacists_decide(kb):
    kb.import_candidates([_cand("max_daily_dose", "metformin", "max_daily_dose:oral",
                                {"max_daily_dose_mg": 2550.0, "route": "oral", "population": "adult"})], "b1")
    unregistered = _pharmacist("rph.unreg", register=False)
    cid = _pending(unregistered)[0]["id"]
    assert unregistered.post(f"/v1/knowledge/candidates/{cid}/decision", json={"action": "approve"}).status_code == 403
    doctor = auth_client(("doctor",), username="kb-doctor")
    assert doctor.post(f"/v1/knowledge/candidates/{cid}/decision", json={"action": "approve"}).status_code == 403
    rph = _pharmacist()
    r = rph.post(f"/v1/knowledge/candidates/{cid}/decision", json={"action": "approve", "note": "matches PI 2.1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "approved" and body["decided_by"] == "rph.lee" and body["reviewer"]["license_state"] == "CA"
    log = auth_client(roles=("auditor",)).get("/v1/audit/logs?limit=20").json()["recent_entries"]
    ev = [e for e in log if e["event_type"] == "KB_RULE_APPROVED"][-1]
    assert ev["user_id"] == "rph.lee" and ev["payload"]["candidate_id"] == cid and ev["payload"]["value_sha256"]


def test_value_validation_and_no_value_means_no_approval(kb):
    kb.import_candidates([
        _cand("max_daily_dose", "metformin", "max_daily_dose:oral", None),
        _cand("contraindication", "metformin", "contraindication:medrt:D051437",
              {"condition": "Renal Insufficiency", "condition_terms": ["renal insufficiency"], "icd10cm_prefixes": [],
               "severity": "contraindicated", "message": "Metformin is contraindicated in renal insufficiency."})], "b1")
    rph = _pharmacist()
    items = {i["kind"]: i for i in _pending(rph)}
    dose = items["max_daily_dose"]["id"]
    r = rph.post(f"/v1/knowledge/candidates/{dose}/decision", json={"action": "approve"})
    assert r.status_code == 422 and "value" in r.text                                  # abstain: nothing to approve
    r = rph.post(f"/v1/knowledge/candidates/{dose}/decision", json={"action": "approve", "value": {"max_daily_dose_mg": -5}})
    assert r.status_code == 422
    ci = items["contraindication"]["id"]
    bad = {"condition": "Renal Insufficiency", "condition_terms": ["renal insufficiency"], "icd10cm_prefixes": ["ZZZ.99"],
           "severity": "contraindicated", "message": "Metformin is contraindicated in renal insufficiency."}
    r = rph.post(f"/v1/knowledge/candidates/{ci}/decision", json={"action": "approve", "value": bad})
    assert r.status_code == 422 and "ZZZ.99" in r.text                                 # ICD closed set
    bad["severity"] = "deadly"
    assert rph.post(f"/v1/knowledge/candidates/{ci}/decision", json={"action": "approve", "value": bad}).status_code == 422
    r = rph.post(f"/v1/knowledge/candidates/{dose}/decision", json={
        "action": "approve", "value": {"max_daily_dose_mg": 2000, "route": "oral", "population": "adult"}})
    assert r.status_code == 200 and r.json()["final"]["max_daily_dose_mg"] == 2000


def test_changed_evidence_creates_a_new_version(kb):
    c1 = _cand("max_daily_dose", "metformin", "max_daily_dose:oral",
               {"max_daily_dose_mg": 2550.0, "route": "oral", "population": "adult"}, text="old label: 2550 mg")
    kb.import_candidates([c1], "b1")
    rph = _pharmacist()
    old = _pending(rph)[0]["id"]
    rph.post(f"/v1/knowledge/candidates/{old}/decision", json={"action": "approve"})
    c2 = dict(c1, evidence=_ev("new label: 2000 mg"), proposed={"max_daily_dose_mg": 2000.0, "route": "oral", "population": "adult"})
    assert kb.import_candidates([c2], "b2")["new_version"] == 1
    new = _pending(rph)[0]
    assert new["supersedes_id"] == old
    from src.knowledge import runtime
    assert runtime.current().max_dose("metformin")["max_daily_dose_mg"] == 2550.0     # old still active
    rph.post(f"/v1/knowledge/candidates/{new['id']}/decision", json={"action": "approve"})
    assert runtime.current().max_dose("metformin")["max_daily_dose_mg"] == 2000.0
    assert rph.get(f"/v1/knowledge/candidates/{old}").json()["status"] == "superseded"


def test_review_completion_needs_no_pending_items(kb):
    kb.import_candidates([_cand("max_daily_dose", "metformin", "max_daily_dose:oral",
                                {"max_daily_dose_mg": 2550.0, "route": "oral", "population": "adult"})], "b1")
    rph = _pharmacist()
    rx = _rx("metformin")
    r = rph.post(f"/v1/knowledge/drugs/{rx}/complete", json={})
    assert r.status_code == 409 and r.json()["detail"]["pending"] == 1
    cid = _pending(rph)[0]["id"]
    rph.post(f"/v1/knowledge/candidates/{cid}/decision", json={"action": "reject", "note": "no fixed maximum"})
    assert rph.post(f"/v1/knowledge/drugs/{rx}/complete", json={}).status_code == 200
    st = rph.get("/v1/knowledge/status").json()
    assert st["covered_drugs"] == 1 and st["by_status"]["rejected"] == 1


# ------------------------------------------------------------------ development: approved rules on top


def test_unapproved_candidate_never_fires_and_approved_one_cites_the_pharmacist(kb):
    kb.import_candidates([_cand("max_daily_dose", "metformin", "max_daily_dose:oral",
                                {"max_daily_dose_mg": 1500.0, "route": "oral", "population": "adult"})], "b1")
    note = "Diagnosis: Type 2 diabetes mellitus\nRx:\nTab Metformin 1000 mg BD x 30 days"
    res = _submit(note)["result"]
    assert not [a for a in res["safety_alerts"] if a["alert_type"] == "maximum_dose_exceeded"]      # 2000 < demo 2550; pending ignored
    rph = _pharmacist()
    r = rph.post(f"/v1/knowledge/candidates/{_pending(rph)[0]['id']}/decision", json={"action": "approve"})
    assert r.status_code == 200, r.text
    res = _submit(note)["result"]
    a = next(a for a in res["safety_alerts"] if a["alert_type"] == "maximum_dose_exceeded")
    assert "1500" in a["message"] and "Pat Lee" in a["source_reference"] and "FDA prescribing information" in a["source_reference"]


# ------------------------------------------------------------------ pharmacist_reviewed mode


def _cover(rph, *drugs):
    for d in drugs:
        assert rph.post(f"/v1/knowledge/drugs/{_rx(d)}/complete", json={}).status_code == 200


def _sign_all(rph):
    for f in rph.get("/v1/knowledge/files").json()["files"]:
        assert rph.post("/v1/knowledge/files/signoff", json={"file": f["file"]}).status_code == 200


def test_reviewed_mode_flags_uncovered_drugs_and_needs_a_pharmacist(kb, monkeypatch):
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    rph = _pharmacist()
    _sign_all(rph)
    res = _submit("Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD x 30 days")
    did, r = res["document_id"], res["result"]
    assert r["overall_status"] == "mandatory_review"
    assert any(x.startswith("no_reviewed_drug_knowledge:Amlodipine") for x in r["routing_reasons"])
    coder = auth_client(("coder",), username="kb-coder")
    rv = coder.post(f"/v1/documents/{did}/review", json={"action": "accept"})
    assert rv.status_code == 403 and "pharmacist" in rv.text
    assert rph.post(f"/v1/documents/{did}/review", json={"action": "accept"}).status_code == 200
    _cover(rph, "amlodipine")
    r2 = _submit("Diagnosis: Essential hypertension\nRx:\nTab Amlodipine 5 mg OD x 30 days")["result"]
    assert not any(x.startswith("no_reviewed_drug_knowledge") for x in r2["routing_reasons"])


def test_reviewed_mode_unsigned_curated_file_is_off_and_flagged(kb, monkeypatch):
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    rph = _pharmacist()
    _cover(rph, "simvastatin", "clarithromycin")
    note = "Diagnosis: Hyperlipidaemia\nRx:\nTab Simvastatin 40 mg OD\nTab Clarithromycin 500 mg BD x 7 days"
    r = _submit(note)["result"]
    assert any(x.startswith("knowledge_file_not_reviewed:ddi_rules.json") for x in r["routing_reasons"])
    assert not [a for a in r["safety_alerts"] if a["alert_type"] == "drug_drug_interaction"]           # curated overlay off, DDInter off
    assert rph.post("/v1/knowledge/files/signoff", json={"file": "ddi_rules.json"}).status_code == 200
    r = _submit(note)["result"]
    assert [a for a in r["safety_alerts"] if a["alert_type"] == "drug_drug_interaction"]                # signed curated rule applies
    assert not any(x.startswith("knowledge_file_not_reviewed:ddi_rules.json") for x in r["routing_reasons"])


def test_signoff_is_void_when_the_file_changes(kb, monkeypatch, tmp_path):
    from src.knowledge import runtime
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    safety = tmp_path / "safety"
    safety.mkdir()
    for f in ("ddi_rules.json", "contraindications.json", "allergy_cross_reactivity.json"):
        (safety / f).write_text((settings.SAFETY_DIR / f).read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(settings, "SAFETY_DIR", safety)
    rph = _pharmacist()
    rph.post("/v1/knowledge/files/signoff", json={"file": "ddi_rules.json"})
    assert runtime.current().file_signed("ddi_rules.json")
    rules = json.loads((safety / "ddi_rules.json").read_text(encoding="utf-8"))
    (safety / "ddi_rules.json").write_text(json.dumps(rules[:-1]), encoding="utf-8")
    runtime.invalidate()
    assert not runtime.current().file_signed("ddi_rules.json")
    st = {f["file"]: f for f in rph.get("/v1/knowledge/files").json()["files"]}
    assert st["ddi_rules.json"]["status"] == "changed_since_signoff"


def _icd_has(code):
    from src.terminology.loader import get_icd_catalog
    return get_icd_catalog().current.get_code(code) is not None


# The contraindication candidate uses ICD-10-CM prefix J45 (asthma). Approval validates prefixes
# against the loaded edition (closed set), and the JSON stub catalog has no J45, so this needs the
# built ICD-10-CM store (python -m src.terminology.ingest icd), which CI does not have.
@pytest.mark.skipif(not _icd_has("J45"), reason="needs the ICD-10-CM store (J45 not in the loaded edition)")
def test_reviewed_ddi_contraindication_and_pregnancy_rules_fire(kb, monkeypatch):
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    kb.import_candidates([
        _cand("ddi", "omeprazole", "", {"severity": "major", "message": "Omeprazole raises clarithromycin exposure."},
              other="clarithromycin"),
        _cand("contraindication", "propranolol", "contraindication:medrt:D001249",
              {"condition": "Asthma", "condition_terms": ["asthma"], "icd10cm_prefixes": ["J45"],
               "severity": "contraindicated", "message": "Propranolol is contraindicated in asthma."}),
        _cand("pregnancy", "atorvastatin", "pregnancy",
              {"severity": "major", "text": "Reviewed: avoid atorvastatin in pregnancy."})], "b1")
    rph = _pharmacist()
    _sign_all(rph)
    preg_note = "Female, 30 years. Pregnant, 20 weeks.\nAllergies: NKDA\nDiagnosis: Hyperlipidaemia\nRx:\nTab Atorvastatin 20mg OD"
    assert not [a for a in _submit(preg_note)["result"]["safety_alerts"] if "Reviewed: avoid" in a["message"]]
    for i in _pending(rph):
        assert rph.post(f"/v1/knowledge/candidates/{i['id']}/decision", json={"action": "approve"}).status_code == 200
    _cover(rph, "omeprazole", "clarithromycin", "propranolol", "atorvastatin")
    r = _submit("Diagnosis: Asthma\nRx:\nTab Omeprazole 20 mg OD\nTab Clarithromycin 500 mg BD x 7 days\n"
                "Tab Propranolol 40 mg BD")["result"]
    kinds = {(a["alert_type"], a["severity"]) for a in r["safety_alerts"]}
    assert ("drug_drug_interaction", "major") in kinds and ("drug_disease_contraindication", "contraindicated") in kinds
    ddi = next(a for a in r["safety_alerts"] if a["alert_type"] == "drug_drug_interaction")
    assert "Pat Lee" in ddi["source_reference"]
    preg = [a for a in _submit(preg_note)["result"]["safety_alerts"] if "Reviewed: avoid" in a["message"]]
    assert preg and preg[0]["severity"] == "major" and "Pat Lee" in preg[0]["source_reference"]


def test_ddinter_is_development_only(kb, monkeypatch):
    from src.safety.ddi_checker import DDIChecker
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    assert "DDInter" not in DDIChecker().active_source_names()
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "licensed")
    assert "DDInter" not in DDIChecker().active_source_names()


# ------------------------------------------------------------------ configuration and labels


def test_production_accepts_a_named_pharmacist_reviewed_kb():
    base = {k: v for k, v in PRODUCTION_BASE.items() if not k.startswith("KNOWLEDGE_BASE")}
    Settings(**base, KNOWLEDGE_BASE_CLASS="pharmacist_reviewed", KNOWLEDGE_BASE_NAME="CDS reviewed KB 2026.12")
    with pytest.raises(ValueError):
        Settings(**base, KNOWLEDGE_BASE_CLASS="pharmacist_reviewed")
    with pytest.raises(ValueError):
        Settings(**base, KNOWLEDGE_BASE_CLASS="development", KNOWLEDGE_BASE_NAME="x")


def test_label_and_notice(kb, monkeypatch):
    from src.pipeline.orchestrator import knowledge_base_label, knowledge_base_notice
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_NAME", "CDS reviewed KB 2026.12")
    assert knowledge_base_label().startswith("pharmacist-reviewed: CDS reviewed KB 2026.12")
    assert knowledge_base_notice() is None


def test_production_startup_needs_a_reviewer_and_a_covered_drug(kb, monkeypatch):
    from src.knowledge import runtime
    monkeypatch.setattr(settings, "KNOWLEDGE_BASE_CLASS", "pharmacist_reviewed")
    with pytest.raises(RuntimeError, match="reviewer"):
        runtime.check_ready_for_production()
    rph = _pharmacist()
    with pytest.raises(RuntimeError, match="covered"):
        runtime.check_ready_for_production()
    _cover(rph, "metformin")
    runtime.check_ready_for_production()


def test_review_ui_is_wired():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "frontend"
    html, js = (root / "index.html").read_text(encoding="utf-8"), (root / "app.js").read_text(encoding="utf-8")
    assert 'id="kbModal"' in html and 'id="kbBtn"' in html
    for path in ("/v1/knowledge/candidates", "/v1/knowledge/status", "/v1/knowledge/files/signoff", "/v1/knowledge/drugs/"):
        assert path in js
    assert "The source gave no single value" in js                 # abstain is visible to the pharmacist
