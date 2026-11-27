"""
Relational persistence (D1) with SQLAlchemy 2.

DATABASE_URL defaults to SQLite in RUNTIME_DIR; PostgreSQL works with
postgresql+psycopg://user:pass@host:5432/dbname (psycopg 3 driver installed).
Tables: documents, jobs, reviews, feedback, users, sessions, tenant_config, deid_maps.
No raw document text is stored in the database: raw bytes live in the write-once raw store,
referenced by SHA-256. Results are stored as the canonical JSON (contains clinical data -
protect the database accordingly).
"""

import threading
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
                        create_engine, event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from src.config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("tenant_id", "sha256", name="uq_document_tenant_sha"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    content_type: Mapped[str] = mapped_column(String(32))
    size_bytes: Mapped[int] = mapped_column(Integer)
    filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), index=True)  # queued|processing|completed|failed|dead_letter|ocr_unavailable
    overall_status: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    patient_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    encounter_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    date_of_service: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    jurisdiction: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    submitted_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    restricted: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)   # G5
    reprocess_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)   # set while a reprocess is pending
    result_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ocr_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # E1 intake: tokens, flags, crop ids
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)  # never PHI
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)  # queued|processing|completed|retry|dead_letter
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    locked_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    locked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # exception class + code, no PHI
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Review(Base):
    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    reviewer_id: Mapped[str] = mapped_column(String(128))
    reviewer_role: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(16))
    payload_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditSample(Base):
    """Random second review of an accepted quick-approval document (F4, FSD M8: automation bias)."""
    __tablename__ = "audit_samples"
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    original_reviewer: Mapped[str] = mapped_column(String(128))
    original_action: Mapped[str] = mapped_column(String(16))
    sample_rate: Mapped[float] = mapped_column(Float)
    selected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="pending")      # pending | completed
    second_reviewer: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    agrees: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    comments_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class FhirPush(Base):
    """Outbound FHIR transaction for an approved document (G4). No PHI: ids, status codes, counts."""
    __tablename__ = "fhir_pushes"
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")   # queued | retry | sent | failed | dead_letter
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_http_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    review_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    server_locations_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class RestrictedPatient(Base):
    """G5: a patient whose documents need break-glass access (VIP, staff member, sensitive case...)."""
    __tablename__ = "restricted_patients"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    patient_ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BreakGlassGrant(Base):
    """G5: time-limited emergency access to ONE document or ONE patient. Justification is encrypted."""
    __tablename__ = "break_glass_grants"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    username: Mapped[str] = mapped_column(String(128), index=True)
    role: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(16))                        # document | patient
    document_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    patient_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reason_code: Mapped[str] = mapped_column(String(40))
    justification_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditEvent(Base):
    """G7: hash-chained audit record (AUDIT_BACKEND=database). Same fields and hashing as the file chain.
    sequence is the primary key, so concurrent writers cannot both append after the same head."""
    __tablename__ = "audit_events"
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    timestamp: Mapped[str] = mapped_column(String(40))
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    document_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    previous_hash: Mapped[str] = mapped_column(String(64))
    payload_hash: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[str] = mapped_column(Text)
    entry_hash: Mapped[str] = mapped_column(String(64))


class ResultHistory(Base):
    """A result replaced by reprocessing (new pipeline / rules / knowledge-base version, or a
    development re-analysis). Kept so the reasoning behind any earlier output can be reviewed."""
    __tablename__ = "result_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(String(64), ForeignKey("documents.id"), index=True)
    result_json: Mapped[str] = mapped_column(Text)
    overall_status: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    fingerprint: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    reason: Mapped[str] = mapped_column(String(32))            # version_changed | reanalyze | requeue
    superseded_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    superseded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KbCandidate(Base):
    """Phase I: one version of a knowledge rule candidate (pending -> approved | rejected -> superseded).
    Knowledge is global (not per tenant). Only approved, not superseded rows reach the safety checks."""
    __tablename__ = "kb_candidates"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), index=True)        # stable identity across versions
    kind: Mapped[str] = mapped_column(String(32), index=True)
    drug_rxcui: Mapped[str] = mapped_column(String(32), index=True)
    drug_name: Mapped[str] = mapped_column(String(200), index=True)
    other_rxcui: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    subject: Mapped[str] = mapped_column(String(200))
    context_json: Mapped[str] = mapped_column(Text, default="{}")
    proposed_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    options_json: Mapped[str] = mapped_column(Text, default="[]")
    evidence_json: Mapped[str] = mapped_column(Text, default="[]")
    evidence_sha256: Mapped[str] = mapped_column(String(64))
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)      # pending|approved|rejected|superseded
    supersedes_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    import_batch: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    final_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decided_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reviewer_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)   # name + licence at decision time
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class KbReviewer(Base):
    """Pharmacists an admin has registered as knowledge reviewers (client decision: named, US-licensed)."""
    __tablename__ = "kb_reviewers"
    username: Mapped[str] = mapped_column(String(128), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    license_state: Mapped[str] = mapped_column(String(2))
    license_number: Mapped[str] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    registered_by: Mapped[str] = mapped_column(String(128))
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KbDrugCoverage(Base):
    """A drug whose knowledge review a pharmacist has completed."""
    __tablename__ = "kb_drug_coverage"
    rxcui: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    completed_by: Mapped[str] = mapped_column(String(128))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class KbFileSignoff(Base):
    """Pharmacist sign-off of a curated knowledge file, valid only for this exact content (sha256)."""
    __tablename__ = "kb_file_signoffs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file: Mapped[str] = mapped_column(String(100), index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    signed_by: Mapped[str] = mapped_column(String(128))
    reviewer_json: Mapped[str] = mapped_column(Text)
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Feedback(Base):
    __tablename__ = "feedback"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(64), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    reviewer_id: Mapped[str] = mapped_column(String(128))
    reviewer_role: Mapped[str] = mapped_column(String(32))
    item_type: Mapped[str] = mapped_column(String(32))
    reason_code: Mapped[str] = mapped_column(String(64), index=True)
    original_value: Mapped[str] = mapped_column(String(255))
    corrected_value: Mapped[str] = mapped_column(String(255))
    deidentified_context: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(128), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    roles: Mapped[str] = mapped_column(String(255))  # comma-separated
    tenant_id: Mapped[str] = mapped_column(String(64))
    mfa_secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # Fernet-encrypted TOTP secret
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SessionRow(Base):
    __tablename__ = "sessions"
    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class TenantConfig(Base):
    __tablename__ = "tenant_config"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    config_json: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class DeidMap(Base):
    __tablename__ = "deid_maps"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    map_enc: Mapped[str] = mapped_column(Text)  # Fernet-encrypted JSON surrogate map
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


_engine = None
_Session = None
_lock = threading.Lock()


# Additive columns introduced after the first release. create_all() never alters existing
# tables, so they are added here (nullable, no data rewrite). Replace with Alembic migrations
# before the first production deployment.
_ADDED_COLUMNS = {"documents": {"ocr_json": "TEXT", "restricted": "BOOLEAN", "reprocess_reason": "VARCHAR(32)"}}


def _add_missing_columns(engine) -> None:
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in _ADDED_COLUMNS.items():
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _enforce_least_privilege(engine) -> None:
    """H2: in production the application's database role must not be able to rewrite audit_events."""
    if settings.ENVIRONMENT != "production":
        return
    from src.storage import pg_admin
    problems = pg_admin.app_privilege_problems(engine)
    if problems:
        raise RuntimeError("database role can rewrite audit_events; run `python -m src.storage.pg_admin init` "
                           "and connect as the application role: " + "; ".join(problems))


def get_engine():
    global _engine, _Session
    with _lock:
        if _engine is None:
            url = settings.DATABASE_URL
            kwargs = {"future": True, "pool_pre_ping": True}
            if url.startswith("sqlite"):
                settings.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
                kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
            _engine = create_engine(url, **kwargs)
            if url.startswith("sqlite"):
                @event.listens_for(_engine, "connect")
                def _pragmas(dbapi_conn, _):
                    cur = dbapi_conn.cursor()
                    cur.execute("PRAGMA journal_mode=WAL")
                    cur.execute("PRAGMA foreign_keys=ON")
                    cur.close()
            Base.metadata.create_all(_engine)
            _add_missing_columns(_engine)
            try:
                _enforce_least_privilege(_engine)
            except Exception:
                _engine.dispose()
                _engine = None
                raise
            _Session = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def session():
    get_engine()
    return _Session()


def reset_engine():
    """Tests only: drop cached engine so a new DATABASE_URL takes effect."""
    global _engine, _Session
    with _lock:
        if _engine is not None:
            _engine.dispose()
        _engine, _Session = None, None
