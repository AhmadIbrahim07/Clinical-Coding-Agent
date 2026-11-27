"""
Phase H: PostgreSQL production hardening (client decision 2026-11-25: PostgreSQL in production).

H1 Production settings: production refuses SQLite, refuses a PostgreSQL connection without
   certificate-verified TLS (sslmode=verify-full / verify-ca; explicit opt-out only for a database
   on the same host or a private container network), and needs the database audit chain with at
   least one anchor destination (HIPAA 45 CFR 164.312(c)(1) integrity, 164.312(e)(1) transmission
   security).
H2 Least privilege: `python -m src.storage.pg_admin init` (run with the owner / admin login)
   creates the schema, a separate application role, and makes audit_events append-only twice
   over: the app role has only SELECT + INSERT on it, and a trigger refuses UPDATE / DELETE /
   TRUNCATE even for roles that do hold the privilege. In production the app refuses to start if
   its role could rewrite the audit table or owns it. (SQL is checked here; behaviour on a real
   server in tests/test_live_services.py.)
H3 Audit anchors: the chain head (chain id, sequence, entry_hash; hashes only, no PHI) is exported
   periodically to a file on another system and/or a webhook. Verification against the anchors
   catches what the chain alone cannot: a database administrator rewriting or truncating the whole
   chain with freshly recomputed hashes.
"""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import delete

from src.config import Settings, settings
from tests.helpers import PRODUCTION_BASE

# ------------------------------------------------------------------ H1 production settings


def test_production_base_is_accepted():
    Settings(**PRODUCTION_BASE)


@pytest.mark.parametrize("url", [
    "sqlite:///var/app.db",
    "postgresql+psycopg://app:pw@db.internal:5432/cds",                     # no TLS
    "postgresql+psycopg://app:pw@db.internal:5432/cds?sslmode=require",     # encrypted but server not verified
    "postgresql+psycopg://app:pw@db.internal:5432/cds?sslmode=prefer",
])
def test_production_rejects_sqlite_and_unverified_tls(url):
    with pytest.raises(ValueError):
        Settings(**{**PRODUCTION_BASE, "DATABASE_URL": url})


def test_production_accepts_verify_ca_and_explicit_private_network_opt_out():
    Settings(**{**PRODUCTION_BASE, "DATABASE_URL": "postgresql+psycopg://app:pw@db:5432/cds?sslmode=verify-ca"})
    Settings(**{**PRODUCTION_BASE, "DATABASE_URL": "postgresql+psycopg://app:pw@postgres:5432/cds",
                "DATABASE_REQUIRE_TLS": False})


def test_production_needs_database_audit_chain_with_an_anchor():
    with pytest.raises(ValueError):
        Settings(**{**PRODUCTION_BASE, "AUDIT_BACKEND": "file"})
    with pytest.raises(ValueError):
        Settings(**{**PRODUCTION_BASE, "AUDIT_ANCHOR_FILE": None})
    Settings(**{**PRODUCTION_BASE, "AUDIT_ANCHOR_FILE": None, "AUDIT_ANCHOR_WEBHOOK_URL": "https://anchor.internal/x"})


def test_database_password_hidden_from_admin_view():
    v = Settings(**PRODUCTION_BASE).public_view()
    assert "pw" not in v["DATABASE_URL"]


# ------------------------------------------------------------------ H2 least privilege


def test_hardening_sql_makes_audit_append_only():
    from src.storage import pg_admin
    sql = "\n".join(pg_admin.hardening_sql("cds_app")).upper()
    assert "REVOKE ALL ON AUDIT_EVENTS FROM CDS_APP" in sql
    assert "GRANT SELECT, INSERT ON AUDIT_EVENTS TO CDS_APP" in sql
    assert "BEFORE UPDATE OR DELETE ON AUDIT_EVENTS" in sql and "BEFORE TRUNCATE ON AUDIT_EVENTS" in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON" in sql                  # ordinary tables
    assert "GRANT USAGE, SELECT ON ALL SEQUENCES" in sql
    assert "GRANT CREATE" not in sql and "SUPERUSER" not in sql


@pytest.mark.parametrize("bad", ["cds_app; DROP TABLE x", "Robert'); --", "", "a" * 64, "1abc", "public"])
def test_role_names_are_validated(bad):
    from src.storage import pg_admin
    with pytest.raises(ValueError):
        pg_admin.hardening_sql(bad)


@pytest.mark.skipif(not settings.DATABASE_URL.startswith("sqlite"), reason="SQLite-only check (CI also runs on PostgreSQL)")
def test_privilege_check_is_not_applicable_on_sqlite():
    from src.storage import pg_admin
    from src.storage.db import get_engine
    assert pg_admin.app_privilege_problems(get_engine()) is None


def test_production_startup_refuses_a_role_that_can_rewrite_the_audit_table(monkeypatch):
    from src.storage import db, pg_admin
    monkeypatch.setattr(pg_admin, "app_privilege_problems", lambda engine: ["UPDATE on audit_events"])
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with pytest.raises(RuntimeError, match="audit_events"):
        db._enforce_least_privilege(object())
    monkeypatch.setattr(pg_admin, "app_privilege_problems", lambda engine: [])
    db._enforce_least_privilege(object())
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(pg_admin, "app_privilege_problems", lambda engine: ["UPDATE on audit_events"])
    db._enforce_least_privilege(object())                                 # only enforced in production


# ------------------------------------------------------------------ H3 audit anchors


@pytest.fixture
def chain(monkeypatch, tmp_path):
    from src.audit import anchor
    from src.audit.db_logger import DatabaseAuditLogger
    from src.storage.db import AuditEvent, session
    with session() as s:
        s.execute(delete(AuditEvent))
        s.commit()
    lg = DatabaseAuditLogger()
    anchor._state.clear()
    monkeypatch.setattr(anchor, "get_audit_logger", lambda: lg)
    monkeypatch.setattr(settings, "AUDIT_ANCHOR_FILE", tmp_path / "anchors.jsonl")
    monkeypatch.setattr(settings, "AUDIT_ANCHOR_WEBHOOK_URL", None)
    return lg


def _rewrite_chain(n_events):
    """What a DBA with full rights could do: drop the chain and build a new, internally valid one."""
    from src.audit.db_logger import DatabaseAuditLogger
    from src.storage.db import AuditEvent, session
    with session() as s:
        s.execute(delete(AuditEvent))
        s.commit()
    lg = DatabaseAuditLogger()
    for i in range(n_events):
        lg.log_event("FORGED", None, {"i": i})
    return lg


def test_export_writes_hash_only_anchor_and_audits_it(chain):
    from src.audit import anchor
    chain.log_event("DOC", "doc-1", {"diagnosis": "Essential hypertension"}, user_id="dr.x")
    out = anchor.export_anchor()
    lines = settings.AUDIT_ANCHOR_FILE.read_text(encoding="utf-8").splitlines()
    a = json.loads(lines[-1])
    assert set(a) == {"chain_id", "sequence", "entry_hash", "anchored_at"}
    assert a["sequence"] == 1 and a["entry_hash"] == chain.read_records()[1]["entry_hash"]
    assert a["chain_id"] == chain.read_records()[0]["entry_hash"]
    assert "hypertension" not in lines[-1] and "dr.x" not in lines[-1]
    assert out["delivered"] == {"file": True}
    last = chain.read_records()[-1]
    assert last["event_type"] == "AUDIT_ANCHOR_EXPORTED" and last["payload"]["sequence"] == 1


def test_verify_passes_on_an_untouched_chain(chain):
    from src.audit import anchor
    for i in range(3):
        chain.log_event("E", None, {"i": i})
        anchor.export_anchor()
    v = anchor.verify_anchors()
    assert v["valid"] and v["anchors_checked"] == 3 and v["problems"] == []


def test_rewritten_chain_passes_its_own_check_but_fails_the_anchors(chain, monkeypatch):
    from src.audit import anchor
    for i in range(3):
        chain.log_event("E", None, {"i": i})
    anchor.export_anchor()
    forged = _rewrite_chain(5)
    monkeypatch.setattr(anchor, "get_audit_logger", lambda: forged)
    assert forged.verify_integrity()                       # internally consistent...
    v = anchor.verify_anchors()
    assert not v["valid"] and any("chain_id" in p or "entry_hash" in p for p in v["problems"])


def test_truncated_chain_fails_the_anchors(chain, monkeypatch):
    from src.audit import anchor
    for i in range(6):
        chain.log_event("E", None, {"i": i})
    anchor.export_anchor()
    # keep the same genesis: delete the tail beyond sequence 2
    from src.storage.db import AuditEvent, session
    with session() as s:
        s.execute(delete(AuditEvent).where(AuditEvent.sequence > 2))
        s.commit()
    v = anchor.verify_anchors()
    assert not v["valid"] and any("missing" in p for p in v["problems"])


def test_webhook_receives_the_anchor_and_failures_never_raise(chain, monkeypatch):
    from src.audit import anchor
    got = []

    def ok(req):
        got.append(json.loads(req.content))
        return httpx.Response(204)
    monkeypatch.setattr(settings, "AUDIT_ANCHOR_WEBHOOK_URL", "https://anchor.internal/hook")
    monkeypatch.setattr(anchor, "_transport", httpx.MockTransport(ok))
    out = anchor.export_anchor()
    assert out["delivered"] == {"file": True, "webhook": True} and got[0]["entry_hash"] == out["anchor"]["entry_hash"]
    monkeypatch.setattr(anchor, "_transport", httpx.MockTransport(lambda r: httpx.Response(500)))
    assert anchor.export_anchor()["delivered"]["webhook"] is False


def test_due_respects_the_interval_and_overdue_raises_an_alert(chain, monkeypatch):
    from src.audit import anchor
    monkeypatch.setattr(settings, "AUDIT_ANCHOR_INTERVAL_MINUTES", 60)
    now = datetime.now(timezone.utc)
    assert anchor.is_due(now)                                  # never anchored
    anchor.export_anchor()
    assert not anchor.is_due(now + timedelta(minutes=30))
    assert anchor.is_due(now + timedelta(minutes=61))
    assert anchor.alerts(now + timedelta(minutes=30)) == []
    al = anchor.alerts(now + timedelta(minutes=130))
    assert al and al[0]["type"] == "audit_anchor_overdue"


def test_no_destination_means_no_anchor_and_no_alert(chain, monkeypatch):
    from src.audit import anchor
    monkeypatch.setattr(settings, "AUDIT_ANCHOR_FILE", None)
    assert not anchor.is_due(datetime.now(timezone.utc)) and anchor.alerts() == []


def test_worker_exports_when_due(chain, monkeypatch):
    from src.audit import anchor
    from src.storage.documents import DocumentService, Worker
    calls = []
    monkeypatch.setattr(anchor, "export_anchor", lambda: calls.append(1))
    monkeypatch.setattr(anchor, "is_due", lambda now=None: True)
    Worker(DocumentService()).process_once()
    assert calls == [1]


def test_audit_logs_endpoint_reports_anchor_check(chain, monkeypatch):
    from src.api import routes
    from src.audit import anchor
    from tests.helpers import auth_client
    monkeypatch.setattr(routes, "audit_logger", chain)
    anchor.export_anchor()
    body = auth_client(roles=("auditor",)).get("/v1/audit/logs?limit=5").json()
    assert body["anchor_check"]["valid"] is True and body["anchor_check"]["anchors_checked"] == 1


# ------------------------------------------------------------------ H4 deployment files


def _compose():
    import yaml
    from pathlib import Path
    return yaml.safe_load((Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8"))


def test_compose_initialises_least_privilege_before_the_agent_starts():
    c = _compose()["services"]
    assert c["db-init"]["command"][-4:] == ["src.storage.pg_admin", "init", "--app-role", "cds_app"]
    assert c["agent"]["depends_on"]["db-init"]["condition"] == "service_completed_successfully"
    env = c["agent"]["environment"]
    assert env["CLINICAL_AGENT_DATABASE_URL"].startswith("postgresql+psycopg://cds_app:")
    assert env["CLINICAL_AGENT_AUDIT_ANCHOR_FILE"]
    assert "cds_app" not in c["db-init"]["environment"]["CLINICAL_AGENT_DB_ADMIN_URL"]


def test_compose_runs_encrypted_backups():
    from pathlib import Path
    c = _compose()["services"]["pg-backup"]
    assert c["command"][-1] == "loop" and c["environment"]["BACKUP_PASSPHRASE"].startswith("${BACKUP_PASSPHRASE:?")
    script = (Path(__file__).resolve().parents[1] / "deploy" / "postgres" / "backup.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in script and "--cipher-algo AES256" in script and "sha256sum -c" in script
    assert "\r\n" not in script                                       # runs in a Linux container


def test_launcher_reads_dotenv_without_overriding_real_environment(tmp_path, monkeypatch):
    import os
    import run
    f = tmp_path / ".env"
    f.write_text("# comment\nCLINICAL_AGENT_H_TEST_A=from-file\nCLINICAL_AGENT_H_TEST_B=from-file\n", encoding="utf-8")
    monkeypatch.setenv("CLINICAL_AGENT_H_TEST_B", "real")
    monkeypatch.delenv("CLINICAL_AGENT_H_TEST_A", raising=False)
    run.load_dotenv(str(f))
    assert os.environ["CLINICAL_AGENT_H_TEST_A"] == "from-file" and os.environ["CLINICAL_AGENT_H_TEST_B"] == "real"
    monkeypatch.delenv("CLINICAL_AGENT_H_TEST_A")
