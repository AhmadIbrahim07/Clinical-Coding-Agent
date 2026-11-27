"""
Phase E3: security tests (OWASP ASVS v4 L2 subset, OWASP LLM Top 10 subset).
The mapping of each test to ASVS / LLM requirements is in docs/SECURITY_TESTING.md.
"""
import re
import time

import jwt
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from src.api.app import app
from src.auth.security import jwt_secret
from tests.helpers import auth_client, unique_text

anon = TestClient(app, raise_server_exceptions=False)

PUBLIC = {("GET", "/health"), ("GET", "/"), ("GET", "/favicon.ico"), ("POST", "/v1/auth/login"),
          ("GET", "/cds-services"), ("GET", "/cds-services/"), ("GET", "/metrics"),   # CDS Hooks discovery is public by spec
}
DOC = "Allergies: NKDA\nDiagnosis: Essential hypertension\nRx:\nTab Amlodipine 5mg OD"


_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def _routes():
    # Top-level routes (includes the few registered with include_in_schema=False on the app itself).
    for r in app.routes:
        if isinstance(r, APIRoute):
            for m in r.methods - {"HEAD", "OPTIONS"}:
                yield m, r.path
    # Routes from included routers, via the public OpenAPI schema. Newer FastAPI versions wrap each
    # included router in a single app.routes entry, so walking app.routes alone misses them. No route
    # inside an included router uses include_in_schema=False today; one that did would be missed here.
    for path, item in app.openapi()["paths"].items():
        for m in item:
            if m.upper() in _HTTP_METHODS:
                yield m.upper(), path


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x" * 64 if "crop" in path else "doc-x", path)


# ------------------------------------------------------------------ V4 access control
@pytest.mark.parametrize("method,path", sorted(set(_routes()) - PUBLIC))
def test_every_non_public_route_requires_authentication(method, path):
    r = anon.request(method, _concrete(path), json={})
    assert r.status_code == 401, f"{method} {path} -> {r.status_code}"


def test_route_inventory_covers_the_included_routers():
    # Guards the parametrisation above: if route discovery silently shrinks (e.g. a FastAPI upgrade
    # changes how included routers appear in app.routes), the auth check would cover almost nothing.
    found = set(_routes())
    for expected in [("POST", "/v1/documents"), ("GET", "/v1/documents/{doc_id}/result"),
                     ("POST", "/v1/auth/logout"), ("GET", "/v1/knowledge/candidates"),
                     ("POST", "/cds-services/medication-prescribe")]:
        assert expected in found, f"{expected} missing from route discovery"
    assert len(found - PUBLIC) >= 50


def test_public_routes_are_the_expected_small_set():
    public_like = {(m, p) for m, p in _routes() if anon.request(m, _concrete(p), json={}).status_code != 401}
    assert public_like <= PUBLIC | {("GET", "/metrics")}


# ------------------------------------------------------------------ V3 session / token handling
def _token(c):
    return c.headers["Authorization"].split()[1]


def test_tampered_alg_none_and_foreign_key_tokens_rejected():
    c = auth_client(("coder",), username="sec-coder")
    tok = _token(c)
    claims = jwt.decode(tok, options={"verify_signature": False})
    forged = {**claims, "roles": ["admin"]}
    attempts = [
        tok[:-4] + ("AAAA" if not tok.endswith("AAAA") else "BBBB"),                       # bad signature
        jwt.encode(forged, "not-the-server-secret-but-long-enough-0123456789", algorithm="HS256"),
        jwt.encode(forged, None, algorithm="none") if "none" in jwt.algorithms.get_default_algorithms() else
        ".".join(tok.split(".")[:2]) + ".",                                                   # alg=none
    ]
    for bad in attempts:
        r = anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {bad}"})
        assert r.status_code == 401


def test_expired_token_rejected():
    c = auth_client(("coder",), username="sec-expired")
    claims = jwt.decode(_token(c), options={"verify_signature": False})
    claims["exp"] = int(time.time()) - 10
    expired = jwt.encode(claims, jwt_secret(), algorithm="HS256")
    assert anon.get("/v1/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


def test_role_matrix():
    auditor = auth_client(("auditor",), username="sec-auditor")
    coder = auth_client(("coder",), username="sec-coder2")
    doctor = auth_client(("doctor",), username="sec-doctor")
    assert auditor.post("/v1/documents", json={"text": unique_text(DOC)}).status_code == 403
    assert coder.get("/v1/admin/config").status_code == 403
    assert coder.post("/v1/admin/terminology/reload").status_code == 403
    assert doctor.get("/v1/audit/logs").status_code == 403
    assert coder.post("/v1/deid/restore", json={"deidentified_text": "x", "map_id": "m"}).status_code == 403
    assert auditor.get("/v1/audit/logs").status_code == 200


def test_tenant_isolation_on_every_document_endpoint():
    a = auth_client()
    did = a.post("/v1/documents", json={"text": unique_text(DOC)}).json()["document_id"]
    b = auth_client(("doctor", "coder", "pharmacist"), username="sec-tenant-b", tenant="tenant_sec_b")
    for path in ("status", "result", "fhir", "ocr"):
        assert b.get(f"/v1/documents/{did}/{path}").status_code == 404, path
    assert b.post(f"/v1/documents/{did}/review", json={"reviewer_role": "doctor", "action": "reject"}).status_code == 404


# ------------------------------------------------------------------ V5 input handling / V7 errors
def test_injection_like_inputs_are_data():
    c = auth_client()
    for q in ("' OR 1=1 --", "\"; DROP TABLE documents; --", "<script>alert(1)</script>", "../../etc/passwd"):
        r = c.get("/v1/codes/search", params={"q": q})
        assert r.status_code in (200, 422)
    assert c.get("/v1/documents/..%2F..%2Fapp.db/status").status_code == 404
    assert c.get("/v1/documents/doc-x/ocr/crops/..%2F..%2Fsecrets.json").status_code == 404


def test_unhandled_errors_do_not_leak_internals(monkeypatch):
    from src.api import routes
    c = TestClient(app, raise_server_exceptions=False)
    c.headers.update(auth_client().headers)

    def boom(*a, **k):
        raise RuntimeError("secret internal detail: Patient John Doe")
    monkeypatch.setattr(routes.documents, "get", boom)
    r = c.get("/v1/documents/doc-x/status")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text and "Traceback" not in r.text and "John Doe" not in r.text
    assert r.json()["detail"] == "Internal server error" and r.json()["request_id"]


# ------------------------------------------------------------------ V14 configuration / headers
def test_security_headers_on_api_and_error_responses():
    for r in (anon.get("/health"), anon.get("/v1/auth/me")):
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["X-Frame-Options"] == "DENY"
        assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_cors_rejects_unknown_origin():
    r = anon.options("/v1/documents", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") != "https://evil.example"
    assert "access-control-allow-credentials" not in {k.lower() for k in r.headers}


def test_oversized_json_body_is_rejected():
    c = auth_client()
    r = c.post("/v1/documents", content=b'{"text": "' + b"a" * (6 * 1024 * 1024) + b'"}',
               headers={"Content-Type": "application/json"})
    assert r.status_code == 413
