"""
Test helpers: authenticated TestClient instances (D2). Users are created once per test
database; admin users are enrolled in TOTP MFA (required for the admin role).
Also usable when legacy modules run as `python -m tests.<name>` (they then use the
configured runtime directory).
"""
import os
import tempfile
import uuid

if "CLINICAL_AGENT_RUNTIME_DIR" not in os.environ:  # `python -m tests.x` without pytest/conftest
    _tmp = tempfile.mkdtemp(prefix="clinical-agent-test-")
    os.environ["CLINICAL_AGENT_RUNTIME_DIR"] = os.path.join(_tmp, "runtime")
    os.environ.setdefault("CLINICAL_AGENT_AUDIT_LOG_DIR", os.path.join(_tmp, "audit"))
    os.environ.setdefault("CLINICAL_AGENT_ENVIRONMENT", "test")

from fastapi.testclient import TestClient  # noqa: E402

from src.api.app import app  # noqa: E402
from src.auth.security import totp  # noqa: E402
from src.auth.service import create_user  # noqa: E402

PASSWORD = "correct-horse-battery-staple"

# Minimal settings that production accepts (Phase H: PostgreSQL with verified TLS, database audit
# chain with an anchor, plus the earlier D/F/G requirements). Tests add the one setting they probe.
PRODUCTION_BASE = dict(
    ENVIRONMENT="production", JWT_SECRET="x" * 40, MALWARE_SCANNER="clamd",
    KNOWLEDGE_BASE_CLASS="licensed", KNOWLEDGE_BASE_NAME="ExampleKB",
    DATABASE_URL="postgresql+psycopg://cds_app:pw@db.internal:5432/cds?sslmode=verify-full",
    AUDIT_BACKEND="database", AUDIT_ANCHOR_FILE="/mnt/anchors/cds.jsonl")
_secrets = {}


def ensure_user(username: str, roles, tenant: str = "default_tenant"):
    key = (username, tenant)
    if key not in _secrets:
        try:
            _secrets[key] = create_user(username, PASSWORD, list(roles), tenant, mfa="admin" in roles)
        except ValueError:
            _secrets.setdefault(key, None)
    return _secrets[key]


def auth_client(roles=("doctor", "coder", "pharmacist"), username: str = None, tenant: str = "default_tenant") -> TestClient:
    username = username or f"user-{'-'.join(sorted(roles))}-{tenant}"
    secret = ensure_user(username, roles, tenant)
    c = TestClient(app)
    body = {"username": username, "password": PASSWORD}
    if secret:
        body["otp"] = totp(secret)
    r = c.post("/v1/auth/login", json=body)
    assert r.status_code == 200, r.text
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    c.username = username
    return c


def unique_text(base: str) -> str:
    """Documents are idempotent by checksum; tests that need a fresh document add a nonce line."""
    return f"{base}\nRef: {uuid.uuid4().hex[:8]}"
