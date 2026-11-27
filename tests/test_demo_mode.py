"""
Public demo mode (CLINICAL_AGENT_DEMO_MODE, default off; portfolio demo on Render).

When on:
- "Continue as guest": POST /v1/auth/guest issues a session for a new guest user with the coder
  role only, in its own demo tenant (guests never see each other's documents).
- A banner on every page: "Demo with synthetic data. Do not enter real patient information."
- File upload, FHIR push, break-glass and every /v1/admin route are refused (403).
- At most DEMO_RATE_LIMIT_PER_MINUTE (20) analyses per minute per client IP (429), notes of at
  most DEMO_MAX_NOTE_CHARS (5,000) characters (413).
- Documents and guest users older than DEMO_RETENTION_HOURS (24) are deleted at startup and every
  DEMO_CLEANUP_INTERVAL_MINUTES (60). The audit trail is never edited.
- SQLite and no ClamAV; OCR and vision models are never loaded.
Unsafe combinations (production, auth off, FHIR push, external APIs) refuse to start.
When off, nothing changes (the guest endpoint does not exist).
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from src.api.app import app
from src.config import DEMO_BANNER, Settings, settings
from src.storage.db import Document, SessionRow, User, session, utcnow
from src.storage.raw_store import RawStore
from tests.helpers import PRODUCTION_BASE, auth_client, unique_text

BANNER = "Demo with synthetic data. Do not enter real patient information."
ROOT = Path(__file__).resolve().parents[1]
NOTE = "Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD x 30 days"


@pytest.fixture
def demo(monkeypatch):
    from src.api import demo as demo_mod
    monkeypatch.setattr(settings, "DEMO_MODE", True)
    demo_mod.reset_limits()
    yield demo_mod
    demo_mod.reset_limits()


def _guest(client: TestClient = None):
    c = client or TestClient(app)
    r = c.post("/v1/auth/guest")
    assert r.status_code == 200, r.text
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return c, r.json()


def _analyze(c: TestClient, text: str):
    r = c.post("/v1/documents", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ settings
def test_defaults():
    f = Settings.model_fields
    assert f["DEMO_MODE"].default is False
    assert f["DEMO_RATE_LIMIT_PER_MINUTE"].default == 20
    assert f["DEMO_MAX_NOTE_CHARS"].default == 5000
    assert f["DEMO_RETENTION_HOURS"].default == 24
    assert f["DEMO_CLEANUP_INTERVAL_MINUTES"].default == 60
    assert DEMO_BANNER == BANNER


def test_unsafe_demo_combinations_refuse_to_start():
    Settings(DEMO_MODE=True)                                        # development / test: fine
    for bad in ({**PRODUCTION_BASE}, {"AUTH_ENABLED": False}, {"FHIR_PUSH_ENABLED": True},
                {"EXTERNAL_APIS_ENABLED": True}):
        with pytest.raises(ValueError):
            Settings(DEMO_MODE=True, **bad)


# ------------------------------------------------------------------ off: nothing changes
def test_demo_off_changes_nothing(monkeypatch):
    monkeypatch.setattr(settings, "DEMO_MODE", False)
    anon = TestClient(app)
    assert anon.post("/v1/auth/guest").status_code == 404
    assert "demo_mode" not in anon.get("/health").json()
    c = auth_client(("coder",))
    r = c.post("/v1/documents/upload", files={"file": ("note.txt", unique_text(NOTE).encode(), "text/plain")})
    assert r.status_code == 200, r.text
    long_note = unique_text(NOTE) + "\n" + "Plan: continue current therapy.\n" * 200   # > 5,000 characters
    assert len(long_note) > 5000
    assert c.post("/v1/documents", json={"text": long_note}).status_code == 200


# ------------------------------------------------------------------ guest sign-in
def test_health_reports_demo_mode(demo):
    assert TestClient(app).get("/health").json()["demo_mode"] is True


def test_guest_sessions_are_coder_only_and_isolated(demo):
    g1, t1 = _guest()
    g2, t2 = _guest()
    assert t1["roles"] == ["coder"] and t2["roles"] == ["coder"]
    assert t1["tenant_id"].startswith("demo-") and t1["tenant_id"] != t2["tenant_id"]
    me = g1.get("/v1/auth/me").json()
    assert me["username"] == t1["username"] and "admin" not in me["roles"]
    doc = _analyze(g1, unique_text(NOTE))
    assert doc["result"]["diagnoses"]
    assert g2.get(f"/v1/documents/{doc['document_id']}/result").status_code == 404
    listed = lambda c: {i["document_id"] for i in c.get("/v1/documents", params={"queue": "all"}).json()["items"]}
    assert doc["document_id"] in listed(g1) and doc["document_id"] not in listed(g2)


def test_guest_sign_in_is_rate_limited(demo, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_GUEST_SIGNINS_PER_MINUTE", 2)
    c = TestClient(app)
    assert [c.post("/v1/auth/guest").status_code for _ in range(3)] == [200, 200, 429]


# ------------------------------------------------------------------ blocked features
def _demo_routes(*prefixes):
    for path, item in app.openapi()["paths"].items():
        if any(path == p or path.startswith(p + "/") for p in prefixes):
            for m in item:
                if m.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                    yield m.upper(), path


def _concrete(path):
    return re.sub(r"\{[^}]+\}", "x", path)


def test_every_admin_and_break_glass_route_is_blocked(demo):
    admin = auth_client(("admin",))
    doctor = auth_client(("doctor",))
    routes = list(_demo_routes("/v1/admin", "/v1/break-glass"))
    assert len(routes) >= 10 and ("POST", "/v1/admin/fhir-push/{doc_id}/retry") in routes
    for m, p in routes:
        for c in (admin, doctor):
            r = c.request(m, _concrete(p), json={})
            assert r.status_code == 403, f"{m} {p} -> {r.status_code}"
            assert "demo" in r.json()["detail"].lower()


def test_anonymous_requests_to_blocked_routes_still_need_sign_in(demo):
    # Without a token the normal authentication answers (401), so "every non-public route requires
    # authentication" holds in demo mode too; signed-in callers get the demo's 403.
    anon = TestClient(app)
    for m, p in [("GET", "/v1/admin/config"), ("POST", "/v1/break-glass"), ("POST", "/v1/documents/upload")]:
        assert anon.request(m, p, json={}).status_code == 401, p


def test_fhir_push_never_runs_in_demo_even_if_switched_on_at_runtime(demo, monkeypatch):
    import httpx
    from src.integration import fhir_push
    sent = []
    monkeypatch.setattr(settings, "FHIR_PUSH_ENABLED", True)         # bypasses the startup check
    monkeypatch.setattr(settings, "FHIR_PUSH_BASE_URL", "https://fhir.hospital.example/r4")
    monkeypatch.setattr(fhir_push, "_transport", httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200)))
    c = auth_client(("doctor", "coder", "pharmacist"), username="demo-fhir-reviewer", tenant="demo-fhir")
    body = _analyze(c, unique_text(NOTE))
    reasons = {a["id"]: {"reason_code": "monitoring_in_place", "justification": "ok"}
               for a in body["result"]["safety_alerts"] if a["severity"] in ("contraindicated", "major")}
    rv = c.post(f"/v1/documents/{body['document_id']}/review", json={"action": "accept", "override_reasons": reasons})
    assert rv.status_code == 200, rv.text
    assert c.get(f"/v1/documents/{body['document_id']}/fhir-push").json()["status"] == "not_queued"
    fhir_push.service().enqueue(body["document_id"], "demo-fhir")      # direct calls are refused too
    assert fhir_push.service().process(body["document_id"]) == "disabled_in_demo"
    assert sent == []


def test_anonymous_analysis_requests_get_401_and_are_not_counted(demo, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_RATE_LIMIT_PER_MINUTE", 1)
    anon = TestClient(app)
    assert [anon.post("/v1/documents", json={"text": "x"}).status_code for _ in range(3)] == [401, 401, 401]
    g, _ = _guest()
    assert g.post("/v1/documents", json={"text": ""}).status_code == 400   # the budget was not used up


def test_file_upload_is_blocked(demo):
    g, _ = _guest()
    r = g.post("/v1/documents/upload", files={"file": ("note.txt", NOTE.encode(), "text/plain")})
    assert r.status_code == 403 and "demo" in r.json()["detail"].lower()


# ------------------------------------------------------------------ limits
def test_note_length_limit(demo):
    g, _ = _guest()
    base = unique_text(NOTE) + "\n"
    exact = base + " " * (5000 - len(base))
    assert len(exact) == 5000
    assert g.post("/v1/documents", json={"text": exact}).status_code == 200
    r = g.post("/v1/documents", json={"text": exact + "x"})
    assert r.status_code == 413 and "5,000" in r.json()["detail"]


def test_analyses_are_rate_limited_per_ip(demo, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_RATE_LIMIT_PER_MINUTE", 3)
    g, _ = _guest()
    codes = [g.post("/v1/documents", json={"text": ""}).status_code for _ in range(4)]
    assert codes[:3] == [400, 400, 400] and codes[3] == 429
    r = g.post("/v1/documents", json={"text": ""})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    other, _ = _guest(TestClient(app, client=("203.0.113.9", 50000)))
    assert other.post("/v1/documents", json={"text": ""}).status_code == 400


@pytest.mark.parametrize("path", ["/v1/documents/x/reanalyze", "/v1/safety/check", "/v1/deid/mask",
                                  "/cds-services/medication-prescribe"])
def test_every_analysis_endpoint_counts(demo, monkeypatch, path):
    monkeypatch.setattr(settings, "DEMO_RATE_LIMIT_PER_MINUTE", 1)
    g, _ = _guest()
    assert g.post(path, json={}).status_code != 429
    assert g.post(path, json={}).status_code == 429


def test_rate_limiter_window_slides():
    from src.api.demo import RateLimiter
    now = [0.0]
    rl = RateLimiter(clock=lambda: now[0])
    assert all(rl.hit("ip", 20) is None for _ in range(20))
    assert rl.hit("ip", 20) == pytest.approx(60.0)
    assert rl.hit("other-ip", 20) is None
    now[0] = 60.5
    assert rl.hit("ip", 20) is None


# ------------------------------------------------------------------ 24 h cleanup
def test_cleanup_deletes_documents_and_guests_older_than_24h(demo):
    from src.audit.logger import get_audit_logger
    g, tok = _guest()
    old = _analyze(g, unique_text(NOTE))
    new = _analyze(g, unique_text(NOTE))
    stale_guest, stale_tok = _guest()
    stale_user = stale_tok["username"]
    with session() as s:
        old_sha = s.get(Document, old["document_id"]).sha256
        s.execute(update(Document).where(Document.id == old["document_id"])
                  .values(received_at=utcnow() - timedelta(hours=25)))
        s.execute(update(User).where(User.username == stale_user).values(created_at=utcnow() - timedelta(hours=25)))
        s.commit()
    assert RawStore().exists(old_sha)
    report = demo.cleanup()
    assert report["documents_deleted"] >= 1 and report["guest_users_deleted"] >= 1
    with session() as s:
        assert s.get(Document, old["document_id"]) is None
        assert s.get(Document, new["document_id"]) is not None
        u = s.scalar(select(User).where(User.username == stale_user))
        assert u is None
    assert not RawStore().exists(old_sha)
    assert g.get(f"/v1/documents/{old['document_id']}/result").status_code == 404
    assert g.get(f"/v1/documents/{new['document_id']}/result").status_code == 200
    assert stale_guest.get("/v1/auth/me").status_code == 401
    assert g.get("/v1/auth/me").status_code == 200             # recent guests keep their session
    assert get_audit_logger().verify_integrity()               # the audit trail is never edited


def test_cleanup_runs_at_startup_and_on_a_schedule(demo, monkeypatch):
    calls = []
    monkeypatch.setattr(demo, "cleanup", lambda: calls.append(time.monotonic()) or {})
    stop = threading.Event()
    t = demo.start_cleanup_scheduler(stop, interval_s=0.05)
    deadline = time.monotonic() + 5
    while len(calls) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    t.join(timeout=2)
    assert len(calls) >= 3 and not t.is_alive()


def test_lifespan_starts_the_scheduler_only_in_demo_mode(monkeypatch):
    from src.api import demo as demo_mod
    started = []
    monkeypatch.setattr(demo_mod, "start_cleanup_scheduler", lambda stop, **kw: started.append(stop))
    monkeypatch.setattr(settings, "DEMO_MODE", False)
    with TestClient(app):
        pass
    assert started == []
    monkeypatch.setattr(settings, "DEMO_MODE", True)
    with TestClient(app):
        pass
    assert len(started) == 1


# ------------------------------------------------------------------ banner on every page
def test_frontend_has_banner_guest_button_and_hides_upload():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    assert re.search(r'id="demoBanner"[^>]*hidden', html) and BANNER in html
    assert re.search(r'id="guestBtn"[^>]*hidden', html) and "Continue as guest" in html
    assert "/v1/auth/guest" in js and "demo_mode" in js
    assert re.search(r'show\("uploadBtn", false\)', js)


def test_printable_report_shows_banner(demo):
    g, _ = _guest()
    doc = _analyze(g, unique_text(NOTE))
    r = g.get(f"/v1/documents/{doc['document_id']}/report")
    assert r.status_code == 200 and BANNER in r.text


# ------------------------------------------------------------------ a real demo process
_PROBE = r"""
import json, re, sys
from pathlib import Path
from fastapi.testclient import TestClient
from src.api.app import app
from src.config import settings
js = Path("frontend/app.js").read_text(encoding="utf-8")
samples = re.findall(r"^  [123]: `(.*?)`", js, re.S | re.M)
with TestClient(app) as c:
    tok = c.post("/v1/auth/guest").json()["access_token"]
    c.headers["Authorization"] = "Bearer " + tok
    codes = [c.post("/v1/documents", json={"text": s}).status_code for s in samples]
    desc = c.get("/openapi.json").json()["info"]["description"]
    health = c.get("/health").json()
heavy = ["rapidocr", "onnxruntime", "cv2", "anthropic", "pypdfium2"]
print(json.dumps({"samples": len(samples), "codes": codes, "heavy": [m for m in heavy if m in sys.modules],
                  "description": desc, "demo_mode": health.get("demo_mode"), "environment": health["environment"],
                  "database": settings.DATABASE_URL.split(":")[0], "scanner": settings.MALWARE_SCANNER}))
"""


def test_demo_process_analyzes_samples_without_ocr_or_vision_models(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLINICAL_AGENT_")}
    env.update(CLINICAL_AGENT_DEMO_MODE="true", CLINICAL_AGENT_ENVIRONMENT="development",
               CLINICAL_AGENT_RUNTIME_DIR=str(tmp_path / "runtime"),
               CLINICAL_AGENT_AUDIT_LOG_DIR=str(tmp_path / "audit"))
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    assert out.returncode == 0, out.stderr[-2000:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["samples"] == 3 and res["codes"] == [200, 200, 200]
    assert res["heavy"] == [], f"OCR / vision modules loaded in demo mode: {res['heavy']}"
    assert BANNER in res["description"] and res["demo_mode"] is True
    assert res["database"] == "sqlite" and res["scanner"] == "none"
