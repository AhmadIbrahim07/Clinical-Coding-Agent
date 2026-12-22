"""
Document service (D1): ingest -> write-once raw store -> job queue -> pipeline -> persisted result.

- Idempotent by (tenant, SHA-256) (FR-105): re-submitting identical bytes returns the existing
  document. Its result is reused only if it was produced by the current pipeline / rules /
  knowledge-base / code version (src/pipeline/versioning.py); otherwise the document is reprocessed
  and the previous result kept in result_history. Reviewed documents are never reprocessed
  automatically (a person signed off that result).
- Processing is a DB-backed job queue. A job is claimed atomically (PostgreSQL: SELECT ... FOR
  UPDATE SKIP LOCKED; SQLite: conditional UPDATE), retried with exponential backoff, and moved
  to the dead-letter queue after JOB_MAX_ATTEMPTS. Job errors store only the exception class
  (never exception text, which may contain PHI).
- PROCESSING_MODE=sync processes inline through the same queue (API returns the result);
  async returns immediately and a worker (in-process thread or `python -m src.worker`) drains it.
"""

import json
import threading
import time
import uuid
from datetime import timedelta
from typing import Optional, Tuple

from sqlalchemy import select, update

from src.config import settings
from src.api.observability import METRICS
from src.ingest.formats import STRUCTURED_KINDS, IngestError, convert, identifier_too_long
from src.schemas.canonical import PipelineResult
from src.storage.db import Document, Job, ResultHistory, Review, session, utcnow
from src.storage.raw_store import RawStore


class DocumentConflict(RuntimeError):
    pass


class DocumentService:
    def __init__(self, orchestrator=None, raw_store: Optional[RawStore] = None):
        self._orchestrator = orchestrator
        self.raw = raw_store or RawStore()

    @property
    def orchestrator(self):
        if self._orchestrator is None:
            from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
            self._orchestrator = ClinicalPipelineOrchestrator()
        return self._orchestrator

    # ------------------------------------------------------------------ ingest
    def ingest(self, data: bytes, *, tenant_id: str, content_type: str = "text", submitted_by: Optional[str] = None,
               filename: Optional[str] = None, document_id: Optional[str] = None, patient_ref: Optional[str] = None,
               encounter_ref: Optional[str] = None, date_of_service: Optional[str] = None,
               jurisdiction: Optional[str] = None, status: str = "queued") -> Tuple[Document, bool]:
        sha, _, _ = self.raw.put(data)
        with session() as s:
            existing = s.scalar(select(Document).where(Document.tenant_id == tenant_id, Document.sha256 == sha))
            if existing:
                return existing, False
            if document_id and s.get(Document, document_id):
                raise DocumentConflict(f"document id {document_id} already used for different content")
            doc = Document(id=document_id or f"doc-{uuid.uuid4().hex[:12]}", tenant_id=tenant_id, sha256=sha,
                           content_type=content_type, size_bytes=len(data), filename=filename, status=status,
                           patient_ref=patient_ref, encounter_ref=encounter_ref, date_of_service=date_of_service,
                           jurisdiction=jurisdiction, submitted_by=submitted_by)
            s.add(doc)
            if status == "queued":
                s.add(Job(document_id=doc.id, status="queued", max_attempts=settings.JOB_MAX_ATTEMPTS))
            s.commit()
            return doc, True

    # ------------------------------------------------------------------ queue
    def claim_next(self, worker_id: str, document_id: Optional[str] = None) -> Optional[Job]:
        now = utcnow()
        with session() as s:
            q = select(Job).where(Job.status.in_(("queued", "retry")), Job.next_run_at <= now)
            if document_id:
                q = q.where(Job.document_id == document_id)
            q = q.order_by(Job.id).limit(1)
            if s.bind.dialect.name == "postgresql":
                q = q.with_for_update(skip_locked=True)
            job = s.scalar(q)
            if job is None:
                return None
            res = s.execute(update(Job).where(Job.id == job.id, Job.status.in_(("queued", "retry")))
                            .values(status="processing", locked_by=worker_id, locked_at=now, attempts=Job.attempts + 1))
            if res.rowcount != 1:
                s.rollback()
                return None
            s.execute(update(Document).where(Document.id == job.document_id).values(status="processing"))
            s.commit()
            return s.get(Job, job.id)

    def _fail(self, job: Job, exc: BaseException):
        with session() as s:
            j = s.get(Job, job.id)
            err = type(exc).__name__
            if j.attempts >= j.max_attempts:
                j.status, j.last_error = "dead_letter", err
                s.execute(update(Document).where(Document.id == j.document_id)
                          .values(status="dead_letter", error_code=err))
            else:
                j.status, j.last_error = "retry", err
                j.next_run_at = utcnow() + timedelta(seconds=settings.JOB_RETRY_BACKOFF_SECONDS * (2 ** (j.attempts - 1)))
                s.execute(update(Document).where(Document.id == j.document_id).values(status="queued", error_code=err))
            j.locked_by = None
            s.commit()

    def run_job(self, job: Job) -> Optional[PipelineResult]:
        with session() as s:
            doc = s.get(Document, job.document_id)
        started = time.perf_counter()
        try:
            data = self.raw.get(doc.sha256)
            intake = None
            if doc.content_type == "text":
                text = data.decode("utf-8")
            elif doc.content_type in STRUCTURED_KINDS:
                try:
                    text, intake, doc = self._structured(doc, data)
                except IngestError as e:
                    # Deterministic refusal (unsupported / malformed / no clinical text): not retried.
                    self._finish_without_result(job, doc.id, e.code)
                    METRICS.inc("ingest_not_processed_total", reason=e.code)
                    return None
            else:
                text, intake = self._ocr(doc, data)
                if intake.ocr_status != "ok":
                    # Deterministic outcome (no engine / no text / unreadable): not retried, never guessed.
                    self._finish_without_result(job, doc.id, intake.ocr_status)
                    METRICS.inc("ocr_not_processed_total", reason=intake.ocr_status)
                    return None
            if len(text) > settings.MAX_DOCUMENT_CHARS:
                # RB-55: refused, not split and not retried; the original stays stored.
                self._finish_without_result(job, doc.id, "text_too_long")
                METRICS.inc("ingest_not_processed_total", reason="text_too_long")
                return None
            from src.storage.tenants import get_tenant_settings
            result = self.orchestrator.process_document(
                text=text, document_id=doc.id, patient_id=doc.patient_ref, encounter_id=doc.encounter_ref,
                date_of_service=doc.date_of_service, jurisdiction=doc.jurisdiction,
                tenant=get_tenant_settings(doc.tenant_id), tenant_id=doc.tenant_id,
                ocr_uncertain_tokens=intake.flagged_tokens() if intake else None,
                ocr_confidence=intake.mean_confidence if intake and intake.source != "text_layer" else None,
                ocr_tokens=intake.tokens if intake and intake.tokens else None)
        except Exception as exc:  # retried / dead-lettered; error class only, no PHI
            self._fail(job, exc)
            METRICS.inc("pipeline_failures_total", error=type(exc).__name__)
            return None
        METRICS.inc("documents_processed_total", overall_status=result.overall_status.value)
        METRICS.observe("pipeline_duration_seconds", time.perf_counter() - started)
        self.save_result(doc.id, result)
        with session() as s:
            s.execute(update(Job).where(Job.id == job.id).values(status="completed", locked_by=None))
            s.commit()
        return result

    # ------------------------------------------------------------------ OCR (E1)
    @property
    def processor(self):
        if getattr(self, "_processor", None) is None:
            from src.ocr.processor import DocumentProcessor
            self._processor = DocumentProcessor()
        return self._processor

    def _ocr(self, doc: Document, data: bytes):
        text, intake, crops = self.processor.extract_with_crops(data, doc.content_type, doc.filename or "upload",
                                                                tenant_id=doc.tenant_id)
        for png in crops.values():
            self.raw.put(png)                      # content-addressed; crop_id == sha256
        v = intake.vision or {}
        if v.get("sent"):
            # Accounting of an external disclosure (HIPAA 164.528 style): who/what/when, never content.
            self.orchestrator.audit_logger.log_event("VISION_LLM_REQUEST", doc.id, {
                "model": v.get("model"), "served_by": v.get("served_by"), "status": v.get("status"),
                "request_id": v.get("request_id"), "redacted_regions": v.get("redacted_regions"),
                "pages": [{"page": p_["page"], "image_sha256": p_["image_sha256"]} for p_ in v.get("pages", [])]},
                user_id=doc.submitted_by)
        self.orchestrator.audit_logger.log_event("OCR_INTAKE", doc.id, {   # counts only, no text
            "status": intake.ocr_status, "source": intake.source, "pages": intake.pages, "engines": intake.engines,
            "mean_confidence": intake.mean_confidence, "flagged_tokens": intake.uncertain_tokens_count,
            "vision_status": v.get("status")})
        with session() as s:
            s.execute(update(Document).where(Document.id == doc.id).values(ocr_json=intake.model_dump_json()))
            s.commit()
        if intake.pages:
            METRICS.inc("ocr_pages_total", value=intake.pages, source=intake.source)
        return text, intake

    def _structured(self, doc: Document, data: bytes):
        """HL7 v2 / FHIR / DOCX -> rendered note (F1). Identifiers from the message fill only the
        fields the submitter left empty; the caller's values always win."""
        from src.ocr.processor import DocumentIntakeResult
        conv = convert(doc.content_type, data)
        md = conv.metadata
        if identifier_too_long(md, patient_ref=doc.patient_ref, encounter_ref=doc.encounter_ref):
            raise IngestError("identifier_too_long")     # RB-58: inputs that do not pass the API (batch)
        fill = {k: md.get(src) for k, src in (("patient_ref", "patient_ref"), ("encounter_ref", "encounter_ref"),
                                               ("date_of_service", "date_of_service"))
                if md.get(src) and not getattr(doc, k)}
        intake = DocumentIntakeResult(document_id=doc.id, file_type=doc.content_type, sha256=doc.sha256,
                                      extracted_text=conv.text, mean_confidence=None, tokens=[],
                                      uncertain_tokens_count=0, quality_indicator="not_assessed",
                                      source=doc.content_type, pages=1)
        with session() as s:
            values = dict(fill, ocr_json=intake.model_dump_json())
            s.execute(update(Document).where(Document.id == doc.id).values(**values))
            s.commit()
            doc = s.get(Document, doc.id)
        self.orchestrator.audit_logger.log_event("STRUCTURED_INTAKE", doc.id, {   # no text, no identifiers
            "format": doc.content_type, "message_type": md.get("message_type"), "filled_fields": sorted(fill)})
        return conv.text, intake, doc

    def _finish_without_result(self, job: Job, document_id: str, status: str):
        with session() as s:
            s.execute(update(Job).where(Job.id == job.id).values(status="completed", locked_by=None))
            s.execute(update(Document).where(Document.id == document_id).values(status=status, error_code=status))
            s.commit()

    def ocr(self, document_id: str, tenant_id: str):
        from src.ocr.processor import DocumentIntakeResult
        d = self.get(document_id, tenant_id)
        return DocumentIntakeResult.model_validate_json(d.ocr_json) if d and d.ocr_json else None

    def process_now(self, document_id: str, worker_id: str = "sync") -> Optional[PipelineResult]:
        job = self.claim_next(worker_id, document_id=document_id)
        return self.run_job(job) if job else None

    def requeue_dead_letter(self, document_id: str, force: bool = False) -> bool:
        """Requeues a dead-lettered job, a file that could not be OCR'd (e.g. after installing an engine),
        or - with force - a completed document that has no human review yet (e.g. after enabling the
        vision LLM). Callers must refuse force for reviewed documents (see has_review)."""
        with session() as s:
            j = s.scalar(select(Job).where(Job.document_id == document_id, Job.status == "dead_letter"))
            if not j:
                d = s.get(Document, document_id)
                allowed = ("ocr_unavailable", "ocr_no_text", "unreadable", "too_large", "text_too_long") + (("completed",) if force else ())
                if d is None or d.status not in allowed:
                    return False
                j = s.scalar(select(Job).where(Job.document_id == document_id))
                if j is None:
                    j = Job(document_id=document_id, status="queued", max_attempts=settings.JOB_MAX_ATTEMPTS)
                    s.add(j)
            j.status, j.attempts, j.next_run_at = "queued", 0, utcnow()
            s.execute(update(Document).where(Document.id == document_id).values(status="queued"))
            s.commit()
            return True

    # ------------------------------------------------------------------ results / reviews
    # ------------------------------------------------------------------ versions / reprocessing
    @staticmethod
    def result_fingerprint(doc: Document) -> Optional[str]:
        if not doc or not doc.result_json:
            return None
        return json.loads(doc.result_json).get("versions", {}).get("fingerprint")

    def is_stale(self, doc: Document) -> bool:
        """True when the stored result was produced by a different pipeline / rules / KB / code version."""
        from src.pipeline.versioning import current_fingerprint
        return bool(doc and doc.result_json) and self.result_fingerprint(doc) != current_fingerprint()

    def reprocess(self, document_id: str, reason: str) -> bool:
        """Queue a completed (or failed) document again; the current result moves to history when the
        new one is saved. Callers refuse reviewed documents (has_review)."""
        with session() as s:
            s.execute(update(Document).where(Document.id == document_id).values(reprocess_reason=reason))
            s.commit()
        ok = self.requeue_dead_letter(document_id, force=True)
        if not ok:
            with session() as s:
                s.execute(update(Document).where(Document.id == document_id).values(reprocess_reason=None))
                s.commit()
        return ok

    def history(self, document_id: str):
        with session() as s:
            rows = list(s.scalars(select(ResultHistory).where(ResultHistory.document_id == document_id)
                                  .order_by(ResultHistory.id)))
            return [{"superseded_at": r.superseded_at.isoformat(), "reason": r.reason, "fingerprint": r.fingerprint,
                     "overall_status": r.overall_status, "superseded_by": r.superseded_by,
                     "result": json.loads(r.result_json)} for r in rows]

    def save_result(self, document_id: str, result: PipelineResult):
        with session() as s:
            old = s.get(Document, document_id)
            new_run = old is not None and old.result_json and \
                json.loads(old.result_json).get("created_at") != result.model_dump(mode="json").get("created_at")
            if new_run:                         # a new pipeline run replaces the result: keep the old one
                                                # (a reviewer saving overrides on the same run is not archived)
                s.add(ResultHistory(document_id=document_id, result_json=old.result_json,
                                    overall_status=old.overall_status, fingerprint=self.result_fingerprint(old),
                                    reason=old.reprocess_reason or "requeue",
                                    superseded_by=result.versions.get("fingerprint")))
            s.execute(update(Document).where(Document.id == document_id).values(
                status="completed", overall_status=result.overall_status.value,
                result_json=result.model_dump_json(), error_code=None, reprocess_reason=None))
            if result.date_of_service and result.date_of_service_source == "document_text":
                # The note's labelled date fills an empty record (used by FHIR push); a submitted date stays.
                s.execute(update(Document).where(Document.id == document_id, Document.date_of_service.is_(None))
                          .values(date_of_service=result.date_of_service))
            s.commit()

    def get(self, document_id: str, tenant_id: str) -> Optional[Document]:
        with session() as s:
            d = s.get(Document, document_id)
            return d if d and d.tenant_id == tenant_id else None  # tenant isolation

    def result(self, document_id: str, tenant_id: str) -> Optional[PipelineResult]:
        d = self.get(document_id, tenant_id)
        return PipelineResult.model_validate_json(d.result_json) if d and d.result_json else None

    def job(self, document_id: str) -> Optional[Job]:
        with session() as s:
            return s.scalar(select(Job).where(Job.document_id == document_id).order_by(Job.id.desc()).limit(1))

    def add_review(self, document_id: str, tenant_id: str, reviewer_id: str, role: str, action: str, payload: dict):
        with session() as s:
            s.add(Review(document_id=document_id, tenant_id=tenant_id, reviewer_id=reviewer_id, reviewer_role=role,
                         action=action, payload_json=json.dumps(payload, default=str)))
            s.commit()

    def latest_review(self, document_id: str) -> Optional[dict]:
        with session() as s:
            r = s.scalar(select(Review).where(Review.document_id == document_id).order_by(Review.id.desc()).limit(1))
            if r is None:
                return None
            return {"action": r.action, "reviewer_id": r.reviewer_id, "reviewer_role": r.reviewer_role,
                    "created_at": r.created_at.isoformat()}

    def completed(self, tenant_id: str, since=None, until=None, limit: int = 5000):
        """Completed documents of one tenant, newest first (for tenant-wide exports)."""
        with session() as s:
            q = select(Document).where(Document.tenant_id == tenant_id, Document.result_json.is_not(None))
            if since is not None:
                q = q.where(Document.received_at >= since)
            if until is not None:
                q = q.where(Document.received_at < until)
            return list(s.scalars(q.order_by(Document.received_at.desc()).limit(limit)))

    _PRIORITY = {"hold_verify_prescriber": 0, "mandatory_review": 1, "ready_for_quick_approval": 2}

    def worklist(self, tenant_id: str, queue: str = "to_review", limit: int = 100, offset: int = 0) -> list:
        """F8 reviewer queue. to_review: completed without a human decision, hold > mandatory >
        quick, oldest first. reviewed / all: newest first."""
        with session() as s:
            docs = list(s.scalars(select(Document).where(Document.tenant_id == tenant_id,
                                                         Document.result_json.is_not(None))))
            latest = {}
            for r in s.scalars(select(Review).where(Review.tenant_id == tenant_id).order_by(Review.id)):
                latest[r.document_id] = r
        if queue == "to_review":
            docs = [d for d in docs if d.id not in latest]
            docs.sort(key=lambda d: (self._PRIORITY.get(d.overall_status, 3), d.received_at))
        else:
            if queue == "reviewed":
                docs = [d for d in docs if d.id in latest]
            docs.sort(key=lambda d: d.received_at, reverse=True)
        from src.security.break_glass import is_restricted, restricted_patients
        restricted = restricted_patients(tenant_id)
        out = []
        for d in docs[offset:offset + limit]:
            res = PipelineResult.model_validate_json(d.result_json)
            rv = latest.get(d.id)
            out.append({"document_id": d.id, "received_at": d.received_at.isoformat(), "content_type": d.content_type,
                        "status": d.status, "overall_status": d.overall_status, "patient_ref": d.patient_ref,
                        "encounter_ref": d.encounter_ref, "has_review": rv is not None,
                        "review_action": rv.action if rv else None, "reviewed_by": rv.reviewer_id if rv else None,
                        "diagnoses_count": len(res.diagnoses), "medications_count": len(res.medications),
                        "severe_alerts_count": sum(1 for a in res.safety_alerts
                                                   if a.severity.value in ("contraindicated", "major")),
                        "routing_reasons": res.routing_reasons[:5],
                        "restricted": is_restricted(d, restricted), "submitted_by": d.submitted_by})
        return out

    def has_review(self, document_id: str) -> bool:
        with session() as s:
            return s.scalar(select(Review.id).where(Review.document_id == document_id).limit(1)) is not None


class Worker:
    """Background worker draining the job queue (in-process thread or `python -m src.worker`)."""

    def __init__(self, service: DocumentService, worker_id: Optional[str] = None):
        self.service = service
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def process_once(self) -> bool:
        if settings.FHIR_PUSH_ENABLED:                     # G4: drain due FHIR pushes alongside documents
            from src.integration import fhir_push
            fhir_push.service().process_due()
        try:                                               # H3: export the audit chain head when due
            from src.audit import anchor
            if anchor.is_due():
                anchor.export_anchor()
        except Exception:
            pass                                           # reported by the overdue alert
        job = self.service.claim_next(self.worker_id)
        if job is None:
            return False
        self.service.run_job(job)
        return True

    def _loop(self):
        while not self._stop.is_set():
            try:
                if not self.process_once():
                    self._stop.wait(settings.WORKER_POLL_SECONDS)
            except Exception:
                self._stop.wait(settings.WORKER_POLL_SECONDS)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name=self.worker_id, daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
