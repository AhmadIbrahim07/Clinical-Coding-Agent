"""
FastAPI REST Routes for AI Clinical Coding & Medication Intelligence Agent
Complies with FSD §6 (API Specification).

Phase D:
- Every endpoint requires an authenticated principal with a permitted role (D2); identity,
  role and tenant come from the token, never from the request body.
- Documents, results, reviews and feedback are persisted (D1); raw bytes go to the write-once
  store and ingest is idempotent by checksum per tenant (FR-105). PROCESSING_MODE=sync returns
  the result in the response; async returns 202 and the client polls /status.
- Tenant isolation: a document is only visible inside its tenant.
"""

import hashlib
import json
import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from src.audit.logger import get_audit_logger
from src.auth.service import (ANY_USER, CLINICAL, READERS, AuthError, Principal, current_principal, login,
                              logout, require_roles)
from src.auth.security import REVIEWER_ROLES, fernet
from src.cds_hooks.service import CDSHookRequest, CDSHooksEngine
from src.config import settings
from src.feedback import audit_sampling
from src.ingest.formats import PATIENT_REF_MAX, IngestError, convert, identifier_too_long
from src.integration import fhir_push
from src.security import break_glass, malware
from src.feedback.store import FeedbackItem, get_feedback_store
from src.nlp.deid import PHIDeidentifier, SAFE_HARBOR_COVERAGE, VALIDATION_STATUS
from src.ocr.processor import sniff_file_type
from src.safety.merge import alerts_needing_override
from src.safety.allergy_checker import AllergyChecker
from src.safety.ddi_checker import DDIChecker
from src.schemas.canonical import PipelineResult, ReviewAction
from src.schemas.fhir import build_fhir_bundle
from src.exports.tabular import html_report, result_rows, to_csv
from src.storage.db import DeidMap, session
from src.storage.documents import DocumentConflict, DocumentService
from src.storage.tenants import TenantSettings, get_tenant_settings, put_tenant_settings
from src.terminology.loader import get_icd_catalog, get_rxnorm_catalog
from src.terminology.rxnav_client import get_rxnav_client

router = APIRouter(prefix="/v1")
cds_router = APIRouter(prefix="/cds-services")

audit_logger = get_audit_logger()
icd_catalog = get_icd_catalog()
rx_catalog = get_rxnorm_catalog()
rxnav_client = get_rxnav_client()
ddi_checker = DDIChecker()
allergy_checker = AllergyChecker()
deidentifier = PHIDeidentifier()
feedback_store = get_feedback_store()
cds_engine = CDSHooksEngine()
documents = DocumentService()


def _h(t: Optional[str]) -> Optional[str]:
    return hashlib.sha256(t.encode("utf-8")).hexdigest() if t else None


# ------------------------------------------------------------------ auth
class LoginRequest(BaseModel):
    username: str
    password: str
    otp: Optional[str] = None


@router.post("/auth/login")
def auth_login(req: LoginRequest):
    try:
        tok = login(req.username, req.password, req.otp)
    except AuthError as e:
        audit_logger.log_event("AUTH_LOGIN_FAILED", None, {"username_sha256": _h(req.username), "reason": str(e)})
        raise HTTPException(status_code=401, detail=str(e))
    audit_logger.log_event("AUTH_LOGIN", None, {"roles": tok["roles"], "tenant": tok["tenant_id"]}, user_id=tok["username"])
    return tok


@router.post("/auth/logout")
def auth_logout(p: Principal = Depends(current_principal)):
    logout(p)
    audit_logger.log_event("AUTH_LOGOUT", None, {}, user_id=p.username)
    return {"status": "logged_out"}


@router.get("/auth/me")
def auth_me(p: Principal = Depends(current_principal)):
    return {"username": p.username, "roles": p.roles, "tenant_id": p.tenant_id,
            "reviewer_roles": sorted(set(p.roles) & REVIEWER_ROLES),
            "idle_timeout_minutes": settings.SESSION_IDLE_TIMEOUT_MINUTES}


# ------------------------------------------------------------------ documents
# RB-57: documents.id and the audit document_id are String(64). A longer client id is refused here with 422;
# PostgreSQL would otherwise reject the INSERT (HTTP 500) and SQLite would silently store it.
DOCUMENT_ID_MAX = 64
# RB-58: patient_ref / encounter_ref are String(128): the same failure for patient and encounter identifiers,
# whether the caller sends them or they come from inside an HL7 / FHIR message (_check_message_identifiers).
IDENTIFIER_MAX = PATIENT_REF_MAX


class DocumentSubmissionRequest(BaseModel):
    text: str
    document_id: Optional[str] = Field(None, max_length=DOCUMENT_ID_MAX)
    patient_id: Optional[str] = Field(None, max_length=IDENTIFIER_MAX)
    encounter_id: Optional[str] = Field(None, max_length=IDENTIFIER_MAX)
    date_of_service: Optional[str] = None
    jurisdiction: Optional[str] = None


def _scan_or_reject(data: bytes, kind: str, p: Principal) -> str:
    """Malware scan (F5, FR-102). Fails closed: no verdict -> 503 and nothing is stored."""
    sha = hashlib.sha256(data).hexdigest()
    try:
        r = malware.scan(data, kind)
    except malware.Infected as e:
        audit_logger.log_event("UPLOAD_REJECTED_MALWARE", None, {"input_sha256": sha, "signature": e.signature,
                                                                 "scanner": e.scanner}, user_id=p.username)
        raise HTTPException(status_code=422, detail={"status": "rejected_malware", "signature": e.signature,
                                                     "message": "The file was flagged by the malware scanner and was not stored."})
    except malware.ActiveContent:
        audit_logger.log_event("UPLOAD_REJECTED_MALWARE", None, {"input_sha256": sha, "signature": "pdf_active_content",
                                                                 "scanner": "structural"}, user_id=p.username)
        raise HTTPException(status_code=422, detail={"status": "rejected_active_content",
                                                     "message": "PDFs containing JavaScript or launch actions are not accepted."})
    except malware.ScanError:
        raise HTTPException(status_code=503, detail="Malware scanner unavailable; the upload was not accepted. Try again later.")
    return f"{r['scanner']}:{r['result']}"


def _check_message_identifiers(data: bytes, content_type: str, patient_id: Optional[str],
                               encounter_id: Optional[str]) -> None:
    """RB-58: an identifier inside an HL7 / FHIR message that is too long to store is refused before anything is
    stored, so the caller can resubmit the message with its own identifier. The identifier is not echoed."""
    if content_type not in ("hl7v2", "fhir"):
        return
    try:
        md = convert(content_type, data).metadata
    except IngestError:
        return                                  # reported by the job, as before
    field = identifier_too_long(md, patient_ref=patient_id, encounter_ref=encounter_id)
    if field:
        name = {"patient_ref": "patient_id", "encounter_ref": "encounter_id"}[field]
        raise HTTPException(status_code=422, detail={
            "status": "identifier_too_long", "field": name, "limit": IDENTIFIER_MAX,
            "message": f"The message's {name} has more than {IDENTIFIER_MAX} characters. Nothing was stored: "
                       f"resubmit it with a shorter {name}."})


def _submit(data: bytes, p: Principal, *, content_type: str, filename: Optional[str] = None,
            document_id: Optional[str] = None, patient_id: Optional[str] = None, encounter_id: Optional[str] = None,
            date_of_service: Optional[str] = None, jurisdiction: Optional[str] = None):
    verdict = _scan_or_reject(data, content_type, p)             # F5: before anything is stored
    _check_message_identifiers(data, content_type, patient_id, encounter_id)
    try:
        doc, created = documents.ingest(data, tenant_id=p.tenant_id, content_type=content_type,
                                        submitted_by=p.username, filename=filename, document_id=document_id,
                                        patient_ref=patient_id, encounter_ref=encounter_id,
                                        date_of_service=date_of_service, jurisdiction=jurisdiction)
    except DocumentConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    audit_logger.log_event("DOCUMENT_RECEIVED", doc.id, {"input_sha256": doc.sha256, "bytes": doc.size_bytes,
                                                         "duplicate": not created, "content_type": content_type,
                                                         "malware_scan": verdict},
                           user_id=p.username)
    info: Dict[str, Any] = {"reprocessed": False, "reprocess_blocked": None}
    if not created and doc.status == "completed" and documents.is_stale(doc):
        # Same bytes, older pipeline / rules / knowledge-base / code version: reprocess unless reviewed.
        if documents.has_review(doc.id):
            info["reprocess_blocked"] = "reviewed"
        elif documents.reprocess(doc.id, "version_changed"):
            info["reprocessed"] = True
            audit_logger.log_event("DOCUMENT_REPROCESSED", doc.id, {"reason": "version_changed",
                                   "old_fingerprint": documents.result_fingerprint(doc)}, user_id=p.username)
    if (created or info["reprocessed"]) and settings.PROCESSING_MODE == "sync":
        documents.process_now(doc.id)
    return documents.get(doc.id, p.tenant_id), created, info


def _doc_response(doc, created: bool, info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    info = info or {}
    out: Dict[str, Any] = {"document_id": doc.id, "status": doc.status, "duplicate": not created,
                           "sha256": doc.sha256, "reprocessed": bool(info.get("reprocessed")),
                           "reprocess_blocked": info.get("reprocess_blocked"),
                           "stale": bool(doc.result_json) and documents.is_stale(doc)}
    if doc.result_json:
        result = PipelineResult.model_validate_json(doc.result_json)
        out.update({"overall_status": result.overall_status.value, "diagnoses_count": len(result.diagnoses),
                    "medications_count": len(result.medications), "safety_alerts_count": len(result.safety_alerts),
                    "result": result.model_dump(mode="json")})
    return out


@router.post("/documents", response_model=Dict[str, Any])
def submit_document(req: DocumentSubmissionRequest, response: Response, p: Principal = Depends(require_roles(*CLINICAL))):
    """Ingest a note / prescription. Sync mode returns the result; async mode returns 202 (poll /status)."""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Document text cannot be empty.")
    if len(req.text) > settings.MAX_DOCUMENT_CHARS:              # RB-55: refused before anything is stored
        raise HTTPException(status_code=413, detail={
            "status": "text_too_long", "characters": len(req.text), "limit": settings.MAX_DOCUMENT_CHARS,
            "message": f"Document text has {len(req.text):,} characters; the limit is {settings.MAX_DOCUMENT_CHARS:,}. "
                       f"Nothing was stored or analysed: submit it as separate documents."})
    data = req.text.encode("utf-8")
    kind = sniff_file_type(data)                 # pasted HL7 v2 / FHIR JSON is parsed, not read as prose
    doc, created, info = _submit(data, p, content_type=kind if kind in ("hl7v2", "fhir") else "text",
                           document_id=req.document_id,
                           patient_id=req.patient_id, encounter_id=req.encounter_id,
                           date_of_service=req.date_of_service, jurisdiction=req.jurisdiction)
    if doc.status in ("queued", "processing"):
        response.status_code = 202
    return _doc_response(doc, created, info)


@router.post("/documents/{doc_id}/reanalyze", response_model=Dict[str, Any])
def reanalyze_document(doc_id: str, response: Response, p: Principal = Depends(require_roles(*CLINICAL))):
    """Development / test only: run the current pipeline again on the stored document. The previous
    result is kept in history. Refused in production and for documents with a human review."""
    _owned(doc_id, p)
    if settings.ENVIRONMENT == "production":
        raise HTTPException(status_code=403, detail="Re-analysis is a development tool and is disabled in production.")
    if documents.has_review(doc_id):
        raise HTTPException(status_code=409, detail="Document already has a human review; it cannot be re-analyzed.")
    if not documents.reprocess(doc_id, "reanalyze"):
        raise HTTPException(status_code=409, detail="Document is still being processed.")
    audit_logger.log_event("DOCUMENT_REPROCESSED", doc_id, {"reason": "reanalyze"}, user_id=p.username)
    if settings.PROCESSING_MODE == "sync":
        documents.process_now(doc_id)
    doc = documents.get(doc_id, p.tenant_id)
    if doc.status in ("queued", "processing"):
        response.status_code = 202
    return _doc_response(doc, False, {"reprocessed": True})


@router.get("/documents/{doc_id}/history")
def document_history(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    """Results replaced by reprocessing, oldest first (each with the fingerprint that produced it)."""
    _owned(doc_id, p)
    return {"document_id": doc_id, "history": documents.history(doc_id)}


def _owned(doc_id: str, p: Principal):
    doc = documents.get(doc_id, p.tenant_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    try:                                                    # G5: restricted records need break-glass
        g = break_glass.access(doc, p.username, p.roles)
    except break_glass.BreakGlassError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
    if g is not None:
        audit_logger.log_event("BREAK_GLASS_ACCESS", doc_id, {"grant_id": g.id, "scope": g.scope}, user_id=p.username)
    return doc


# ------------------------------------------------------------------ break-glass (G5)
class BreakGlassRequest(BaseModel):
    document_id: Optional[str] = Field(None, max_length=DOCUMENT_ID_MAX)
    patient_ref: Optional[str] = Field(None, max_length=IDENTIFIER_MAX)
    reason_code: break_glass.Reason
    justification: str


class RestrictionRequest(BaseModel):
    patient_ref: str = Field(..., max_length=IDENTIFIER_MAX)
    restricted: bool = True


class DocRestrictionRequest(BaseModel):
    restricted: bool = True


@router.post("/break-glass")
def break_glass_grant(req: BreakGlassRequest, p: Principal = Depends(require_roles(*READERS))):
    try:
        g = break_glass.grant(p.tenant_id, p.username, p.roles, req.document_id, req.patient_ref, req.reason_code,
                              req.justification)
    except break_glass.BreakGlassError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
    audit_logger.log_event("BREAK_GLASS_GRANTED", g.document_id, {
        "grant_id": g.id, "scope": g.scope, "role": g.role, "reason_code": g.reason_code,
        "patient_ref_sha256": break_glass.h(g.patient_ref), "justification_sha256": break_glass.h(req.justification),
        "expires_at": break_glass.view(g)["expires_at"]}, user_id=p.username)
    return break_glass.view(g)


@router.post("/break-glass/{grant_id}/end")
def break_glass_end(grant_id: str, p: Principal = Depends(require_roles(*READERS))):
    try:
        break_glass.end(grant_id, p.tenant_id, p.username)
    except break_glass.BreakGlassError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
    audit_logger.log_event("BREAK_GLASS_ENDED", None, {"grant_id": grant_id}, user_id=p.username)
    return {"grant_id": grant_id, "status": "ended"}


@router.get("/break-glass")
def break_glass_list(p: Principal = Depends(require_roles("auditor", "admin"))):
    audit_logger.log_event("BREAK_GLASS_REVIEWED_LIST", None, {}, user_id=p.username)
    return {"tenant_id": p.tenant_id, "grants": break_glass.list_grants(p.tenant_id)}


@router.post("/break-glass/{grant_id}/acknowledge")
def break_glass_acknowledge(grant_id: str, p: Principal = Depends(require_roles("auditor", "admin"))):
    try:
        break_glass.acknowledge(grant_id, p.tenant_id, p.username)
    except break_glass.BreakGlassError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
    audit_logger.log_event("BREAK_GLASS_ACKNOWLEDGED", None, {"grant_id": grant_id}, user_id=p.username)
    return {"grant_id": grant_id, "status": "acknowledged"}


@router.post("/admin/restrictions")
def admin_restrict_patient(req: RestrictionRequest, p: Principal = Depends(require_roles("admin"))):
    break_glass.restrict_patient(p.tenant_id, req.patient_ref.strip(), p.username, req.restricted)
    audit_logger.log_event("RESTRICTION_ADDED" if req.restricted else "RESTRICTION_REMOVED", None,
                           {"scope": "patient", "patient_ref_sha256": break_glass.h(req.patient_ref.strip())},
                           user_id=p.username)
    return {"status": "restricted" if req.restricted else "unrestricted"}


@router.post("/admin/documents/{doc_id}/restrict")
def admin_restrict_document(doc_id: str, req: DocRestrictionRequest, p: Principal = Depends(require_roles("admin"))):
    if documents.get(doc_id, p.tenant_id) is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    break_glass.restrict_document(doc_id, req.restricted)
    audit_logger.log_event("RESTRICTION_ADDED" if req.restricted else "RESTRICTION_REMOVED", doc_id,
                           {"scope": "document"}, user_id=p.username)
    return {"document_id": doc_id, "restricted": req.restricted}


@router.get("/documents/{doc_id}/status")
def get_document_status(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    doc = _owned(doc_id, p)
    job = documents.job(doc_id)
    return {"document_id": doc_id, "status": doc.status, "overall_status": doc.overall_status,
            "error_code": doc.error_code, "attempts": job.attempts if job else 0,
            "job_status": job.status if job else None, "has_human_review": documents.has_review(doc_id)}


def _result(doc_id: str, p: Principal) -> PipelineResult:
    if _owned(doc_id, p).status == "purged":
        raise HTTPException(status_code=410, detail="The result was removed under the retention policy.")
    r = documents.result(doc_id, p.tenant_id)
    if r is None:
        raise HTTPException(status_code=409, detail="Result not available yet (see /status).")
    return r


@router.get("/documents/{doc_id}/result", response_model=PipelineResult)
def get_document_result(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    return _result(doc_id, p)


@router.get("/documents/{doc_id}/fhir")
def get_document_fhir(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    r = _result(doc_id, p)
    doc = documents.get(doc_id, p.tenant_id)
    return build_fhir_bundle(r, patient_id=r.patient_id or "patient-1", encounter_id=r.encounter_id or "encounter-1",
                             date_of_service=doc.date_of_service if doc else None)


@router.get("/documents/{doc_id}/fhir-push")
def fhir_push_status(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    """G4: state of the FHIR push of this (approved) document to the EHR."""
    _owned(doc_id, p)
    return fhir_push.service().status(doc_id)


@router.post("/admin/fhir-push/{doc_id}/retry")
def fhir_push_retry(doc_id: str, p: Principal = Depends(require_roles("admin"))):
    _owned(doc_id, p)
    if not settings.FHIR_PUSH_ENABLED:
        raise HTTPException(status_code=409, detail="FHIR push is not enabled.")
    status = fhir_push.service().retry(doc_id)
    audit_logger.log_event("FHIR_PUSH_RETRY_REQUESTED", doc_id, {"result": status}, user_id=p.username)
    return {"document_id": doc_id, "status": status}


@router.get("/documents")
def list_documents(queue: str = Query("to_review", pattern="^(to_review|reviewed|all)$"),
                   limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                   p: Principal = Depends(require_roles(*READERS))):
    """F8 reviewer worklist for the caller's tenant (FSD §11 queue management). Restricted records
    (G5) are listed without details unless the caller submitted them or holds a break-glass grant."""
    items = documents.worklist(p.tenant_id, queue, limit, offset)
    for it in items:
        if it["restricted"] and it.pop("submitted_by") != p.username:
            if break_glass.active_grant(documents.get(it["document_id"], p.tenant_id), p.username) is None:
                for k in ("patient_ref", "encounter_ref", "diagnoses_count", "medications_count",
                          "severe_alerts_count", "routing_reasons", "reviewed_by"):
                    it[k] = None
        else:
            it.pop("submitted_by", None)
    return {"queue": queue, "items": items}


# ------------------------------------------------------------------ exports (F2: BR-043, FSD M9)
def _review_status(doc_id: str) -> str:
    rv = documents.latest_review(doc_id)
    return rv["action"] if rv else "pending_review"


def _csv_response(body: str, filename: str) -> Response:
    return Response(content="\ufeff" + body, media_type="text/csv; charset=utf-8",   # BOM: Excel reads UTF-8
                    headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})


@router.get("/documents/{doc_id}/export.csv")
def export_document_csv(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    r = _result(doc_id, p)
    status = _review_status(doc_id)
    rows = result_rows(r, status)
    audit_logger.log_event("CSV_EXPORTED", doc_id, {"rows": len(rows), "review_status": status}, user_id=p.username)
    return _csv_response(to_csv(rows), f"{doc_id}.csv")


@router.get("/exports/results.csv")
def export_tenant_csv(since: Optional[str] = None, until: Optional[str] = None,
                      p: Principal = Depends(require_roles("coder", "auditor", "admin"))):
    """All completed documents of the caller's tenant (optionally created in [since, until), ISO dates)."""
    from datetime import datetime, timezone

    def _d(v):
        if not v:
            return None
        try:
            d = datetime.fromisoformat(v)
        except ValueError:
            raise HTTPException(status_code=422, detail="since/until must be ISO dates (YYYY-MM-DD)")
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    rows, n, skipped = [], 0, 0
    restricted = break_glass.restricted_patients(p.tenant_id)
    for doc in documents.completed(p.tenant_id, _d(since), _d(until)):
        if break_glass.is_restricted(doc, restricted):          # G5: bulk exports never include restricted records
            skipped += 1
            continue
        rows += result_rows(PipelineResult.model_validate_json(doc.result_json), _review_status(doc.id))
        n += 1
    audit_logger.log_event("CSV_EXPORTED", None, {"scope": "tenant", "documents": n, "rows": len(rows),
                                                  "restricted_skipped": skipped, "since": since, "until": until},
                           user_id=p.username)
    return _csv_response(to_csv(rows), "results.csv")


@router.get("/documents/{doc_id}/report")
def document_report(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    """Printable review report (HTML; use the browser's Print / Save as PDF)."""
    r = _result(doc_id, p)
    review = documents.latest_review(doc_id)
    audit_logger.log_event("REPORT_EXPORTED", doc_id, {"review_status": review["action"] if review else "pending_review"},
                           user_id=p.username)
    return Response(content=html_report(r, review), media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Content-Disposition": f'inline; filename="{doc_id}-report.html"'})


@router.post("/admin/documents/{doc_id}/requeue")
def requeue_document(doc_id: str, force: bool = False, p: Principal = Depends(require_roles("admin"))):
    """Requeue a failed document; `force=true` also reprocesses a completed, not-yet-reviewed one."""
    _owned(doc_id, p)
    if force and documents.has_review(doc_id):
        raise HTTPException(status_code=409, detail="Document already has a human review; it cannot be reprocessed.")
    if not documents.requeue_dead_letter(doc_id, force=force):
        raise HTTPException(status_code=409, detail="Document is not failed (use force=true to reprocess a completed one).")
    audit_logger.log_event("DOCUMENT_REQUEUED", doc_id, {"force": force}, user_id=p.username)
    if settings.PROCESSING_MODE == "sync":
        documents.process_now(doc_id)
    return {"status": documents.get(doc_id, p.tenant_id).status}


def _apply_code_edits(doc_id: str, doc: PipelineResult, review: ReviewAction, p: Principal) -> None:
    """F8: reviewer replaces a suggested code. Closed vocabulary: the code must exist in the ICD
    edition in force for this document (date of service / jurisdiction). The AI suggestion stays as
    an alternative; the reviewer's code becomes codes[0], status confirmed."""
    from src.schemas.canonical import CodeCandidate, CodingStatus
    if review.action not in ("accept", "edit"):
        raise HTTPException(status_code=422, detail={"error": "code_edit_needs_accept_or_edit",
                                                     "message": "Code changes are recorded with accept or edit."})
    stored = documents.get(doc_id, p.tenant_id)
    edition = icd_catalog.select(stored.date_of_service, stored.jurisdiction
                                 or get_tenant_settings(p.tenant_id).jurisdiction).catalog
    by_id = {d.id: d for d in doc.diagnoses}
    planned = []
    for mc in review.modified_codes:
        diag, code = by_id.get(str(mc.get("diagnosis_id"))), str(mc.get("code", "")).strip().upper()
        if diag is None:
            raise HTTPException(status_code=422, detail={"error": "unknown_diagnosis_id", "diagnosis_id": mc.get("diagnosis_id")})
        info = edition.get_code(code) if edition is not None else None
        if info is None:
            raise HTTPException(status_code=422, detail={"error": "unknown_code", "code": code,
                                                         "edition": edition.label if edition is not None else None,
                                                         "message": "Only codes from the ICD edition in force can be selected."})
        planned.append((diag, info))
    for diag, info in planned:
        ai = [c for c in diag.codes if c.code != info["code"]]
        diag.codes = [CodeCandidate(code_system=edition.code_system, code_system_version=edition.edition,
                                    code=info["code"], title=info["title"], billable=info.get("billable"),
                                    confidence=1.0, status=CodingStatus.CONFIRMED, rationale="Selected by reviewer.",
                                    rule_flags=["reviewer_selected"] + list(info.get("rule_flags") or []))] + ai
        diag.status = CodingStatus.CONFIRMED
    documents.save_result(doc_id, doc)


def covered_rules(alerts) -> dict:
    """{alert id: the findings its one override covers} for the audit entry (ADR 0007, D5): type, severity and rule id
    only. A rule id made from a title is left out, because a title can hold a lab value."""
    return {a.id: [{"alert_type": c.alert_type.value, "severity": c.severity.value, "kind": c.kind,
                    "rule_id": None if (c.rule_id or "").startswith(f"{c.alert_type.value}:") else c.rule_id}
                   for c in a.covers] for a in alerts if a.covers}


@router.post("/documents/{doc_id}/review")
def submit_human_review(doc_id: str, review: ReviewAction, p: Principal = Depends(require_roles(*REVIEWER_ROLES))):
    """
    Reviewer decision. Identity comes from the token (body reviewer_id is ignored); the role must
    be one of the reviewer's roles. BRU-4: accept requires override_reasons[alert_id] with a reason
    code and justification for EVERY severe alert; unknown alert ids are rejected.
    """
    doc = _result(doc_id, p)
    allowed = sorted(set(p.roles) & REVIEWER_ROLES)
    role = review.reviewer_role or allowed[0]
    if role not in allowed:
        raise HTTPException(status_code=403, detail=f"reviewer_role must be one of your roles: {allowed}")
    review.reviewer_id, review.reviewer_role = p.username, role

    known_ids = {a.id for a in doc.safety_alerts}
    unknown = sorted(set(review.override_reasons) - known_ids)
    if unknown:
        raise HTTPException(status_code=422, detail={"error": "unknown_alert_ids", "alert_ids": unknown,
                                                     "message": "override_reasons references alert ids that do not exist on this document."})
    if review.modified_codes:
        _apply_code_edits(doc_id, doc, review, p)
    from src.knowledge.runtime import PHARMACIST_ONLY_FLAGS
    needs_rph = [r for r in doc.routing_reasons if r.split(":")[0] in PHARMACIST_ONLY_FLAGS]
    if review.action == "accept" and needs_rph and role != "pharmacist":
        raise HTTPException(status_code=403, detail={
            "error": "pharmacist_review_required", "reasons": needs_rph,
            "message": "Drug knowledge for this document has not been pharmacist-reviewed; only a pharmacist "
                       "(reviewer_role=pharmacist) may accept it."})
    if review.action == "accept":
        severe = alerts_needing_override(doc.safety_alerts)      # BRU-4; INFO / moderate / minor never
        missing = [a for a in severe if a.id not in review.override_reasons]
        if missing:
            raise HTTPException(status_code=422, detail={
                "error": "BRU-4_override_reason_required",
                "message": "Every severe safety alert needs its own override reason (reason_code + justification) before accept.",
                "missing": [{"alert_id": a.id, "title": a.title} for a in missing]})
        for a in severe:
            a.override_reason = review.override_reasons[a.id].reason_code.value
        documents.save_result(doc_id, doc)

    payload = {
        "action": review.action, "reviewer_role": role, "reviewed_at": review.timestamp.isoformat(),
        "result_output_sha256": hashlib.sha256(doc.model_dump_json().encode("utf-8")).hexdigest(),
        "override_reasons": {aid: {"reason_code": r.reason_code.value, "justification_sha256": _h(r.justification)}
                             for aid, r in review.override_reasons.items()},
        "override_covers": covered_rules(a for a in doc.safety_alerts if a.id in review.override_reasons),
        "comments_sha256": _h(review.comments), "modified_codes": review.modified_codes,
        "modified_medications_count": len(review.modified_medications or []),
    }
    documents.add_review(doc_id, p.tenant_id, p.username, role, review.action, payload)
    audit_logger.log_event("HUMAN_REVIEW_DECISION", doc_id, payload, user_id=f"{role}:{p.username}")
    rate = get_tenant_settings(p.tenant_id).audit_sample_rate
    if audit_sampling.maybe_sample(doc_id, p.tenant_id, doc.overall_status.value, review.action, p.username, rate):
        audit_logger.log_event("AUDIT_SAMPLE_SELECTED", doc_id, {"sample_rate": rate}, user_id="system")
    if review.action == "accept" and settings.FHIR_PUSH_ENABLED:        # G4: approved results only (BR-030)
        fhir_push.service().enqueue(doc_id, p.tenant_id)
        audit_logger.log_event("FHIR_PUSH_QUEUED", doc_id, {}, user_id="system:fhir-push")
        if settings.PROCESSING_MODE == "sync":
            fhir_push.service().process(doc_id)
    return {"status": "success", "message": f"Review action '{review.action}' recorded by {role} {p.username}.",
            "document_id": doc_id, "recorded_at": review.timestamp.isoformat()}


MAX_UPLOAD_BYTES = settings.MAX_UPLOAD_MB * 1024 * 1024  # FR-102


OCR_NOT_PROCESSED = {
    "ocr_unavailable": "No OCR engine is installed; the file was stored but not processed.",
    "ocr_no_text": "OCR found no legible text; the file was stored but not processed (nothing was guessed).",
    "unreadable": "The file could not be decoded; it was stored but not processed.",
    "too_large": "The page images (or the unpacked document) exceed the size limit; the file was stored but not processed.",
    "text_too_long": (f"The document text exceeds the {settings.MAX_DOCUMENT_CHARS:,}-character limit; the file was "
                      f"stored but not analysed. Submit it as separate documents."),
    # Structured inputs (F1)
    "malformed_message": "The message could not be parsed; it was stored but not processed.",
    "no_clinical_text": "The message contains no clinical narrative, diagnosis, allergy or order to analyse.",
    "unsupported_fhir_resource": "Only FHIR DocumentReference, Composition or a Bundle holding one of them is accepted.",
    "unsupported_attachment_type": "Only inline text/plain FHIR attachments are accepted.",
    "attachment_not_inline": "FHIR attachments must be inline (base64 data); URLs are never fetched.",
    "identifier_too_long": "The patient or encounter identifier in the message is too long; it was not processed.",
    "multiple_documents": "The bundle holds more than one document; submit one document per request.",
    "multiple_patients": "The bundle holds more than one patient; submit one patient per request.",
}


@router.post("/documents/upload")
async def upload_document_endpoint(response: Response, file: UploadFile = File(...),
                                   patient_id: Optional[str] = Query(None, max_length=IDENTIFIER_MAX),
                                   encounter_id: Optional[str] = Query(None, max_length=IDENTIFIER_MAX), date_of_service: Optional[str] = None,
                                   p: Principal = Depends(require_roles(*CLINICAL))):
    """
    UTF-8 text, PNG/JPEG/TIFF/PDF, HL7 v2, FHIR R4 JSON or DOCX (type by content; others 415;
    >25 MB 413). The original
    file is stored write-once; text comes from the PDF text layer or local OCR (E1) inside the job.
    Low-confidence OCR words are flagged (never corrected) and route the document to hold.
    422 when no text could be obtained (`ocr_unavailable`, `ocr_no_text`, `unreadable`, `too_large`) or the
    text is over MAX_DOCUMENT_CHARS (`text_too_long`, RB-55).
    """
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"File exceeds the {settings.MAX_UPLOAD_MB} MB upload limit (FR-102).")
    kind = sniff_file_type(content)
    if kind is None:
        raise HTTPException(status_code=415, detail="Unsupported file type. Allowed: UTF-8 text, PNG, JPEG, TIFF, PDF, HL7 v2, FHIR R4 JSON, DOCX.")
    doc, created, info = _submit(content, p, content_type=kind, filename=file.filename,
                           patient_id=patient_id, encounter_id=encounter_id, date_of_service=date_of_service)
    if doc.status in OCR_NOT_PROCESSED:
        raise HTTPException(status_code=422, detail={
            "status": doc.status, "document_id": doc.id, "sha256": doc.sha256, "file_type": kind,
            "message": OCR_NOT_PROCESSED[doc.status]})
    if doc.status in ("queued", "processing"):
        response.status_code = 202
    out = _doc_response(doc, created, info)
    intake = documents.ocr(doc.id, p.tenant_id)
    if intake is not None:
        out["intake_metadata"] = intake.model_dump(exclude={"tokens", "extracted_text"})
    elif kind == "text":
        out["intake_metadata"] = {"file_type": "text", "sha256": doc.sha256, "source": "text", "ocr_status": "ok",
                                  "mean_confidence": 1.0, "uncertain_tokens_count": 0, "pages": 1, "engines": []}
    return out


@router.get("/documents/{doc_id}/ocr")
def get_document_ocr(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    """OCR tokens with confidence, flags, alternatives, drug candidates and crop ids (FR-202)."""
    _owned(doc_id, p)
    intake = documents.ocr(doc_id, p.tenant_id)
    if intake is None:
        raise HTTPException(status_code=404, detail="No OCR data for this document.")
    return intake.model_dump()


@router.get("/documents/{doc_id}/original")
def get_document_original(doc_id: str, p: Principal = Depends(require_roles(*READERS))):
    """The stored original image / PDF, so reviewers can verify a transcription against it."""
    doc = _owned(doc_id, p)
    media = {"png": "image/png", "jpeg": "image/jpeg", "tiff": "image/tiff", "pdf": "application/pdf"}.get(doc.content_type)
    if media is None:
        raise HTTPException(status_code=404, detail="No original image for this document.")
    if not documents.raw.exists(doc.sha256):
        raise HTTPException(status_code=410, detail="The original was removed under the retention policy.")
    audit_logger.log_event("ORIGINAL_VIEWED", doc_id, {"content_type": doc.content_type}, user_id=p.username)
    return Response(content=documents.raw.get(doc.sha256), media_type=media,
                    headers={"Cache-Control": "no-store", "Content-Disposition": "inline"})


@router.get("/documents/{doc_id}/ocr/crops/{crop_id}")
def get_document_ocr_crop(doc_id: str, crop_id: str, p: Principal = Depends(require_roles(*READERS))):
    """PNG crop of a flagged OCR token. Only crops referenced by this document are served."""
    if not re.fullmatch(r"[0-9a-f]{64}", crop_id):
        raise HTTPException(status_code=404, detail="crop not found")
    _owned(doc_id, p)
    intake = documents.ocr(doc_id, p.tenant_id)
    if intake is None or crop_id not in {t.crop_id for t in intake.tokens if t.crop_id}:
        raise HTTPException(status_code=404, detail="crop not found")
    return Response(content=documents.raw.get(crop_id), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ terminology / safety (any authenticated user)
class DrugNormalizeRequest(BaseModel):
    query: str


class DirectSafetyCheckRequest(BaseModel):
    medications: List[str]
    allergies: List[str] = []
    diagnoses: List[str] = []
    egfr: Optional[float] = None
    age: Optional[int] = None
    labs: List[str] = []                    # lab results as text, e.g. "K+ 5.9 mmol/L" (ADR 0007)


@router.get("/codes/search")
def search_icd_codes(q: str = Query(..., min_length=2), system: str = "icd10cm", top_k: int = 10,
                     p: Principal = Depends(require_roles(*ANY_USER))):
    return {"query": q, "system": system, "edition": icd_catalog.current.label,
            "results": icd_catalog.search_candidates(q, top_k=top_k)}


@router.post("/drugs/normalize")
def normalize_drug_endpoint(req: DrugNormalizeRequest, p: Principal = Depends(require_roles(*ANY_USER))):
    info = rx_catalog.normalize_drug(req.query)
    if not info:
        raise HTTPException(status_code=404, detail=f"Drug '{req.query}' not found in catalog.")
    return info


@router.post("/safety/check")
def run_direct_safety_check(req: DirectSafetyCheckRequest, p: Principal = Depends(require_roles(*ANY_USER))):
    from src.nlp.med_parser import MedicationParser
    from src.safety.dose_checker import DoseAndContraindicationChecker
    from src.schemas.canonical import CodedDiagnosis
    parser = MedicationParser()
    meds = [m for m in (parser.parse_line(s) for s in req.medications) if m]
    diags = [CodedDiagnosis(documented_text=d) for d in req.diagnoses]
    from src.nlp.labs import extract_labs, labs_to_vitals
    from src.safety.lab_checks import LabChecks
    from src.safety.merge import finalize_alerts
    vitals, labs = {}, extract_labs("\n".join(req.labs))
    labs_to_vitals(labs, vitals)
    vitals.update({k: v for k, v in (("egfr", req.egfr), ("age", req.age)) if v is not None})
    alerts = (ddi_checker.check_interactions(meds) + allergy_checker.check_allergies(meds, req.allergies)
              + DoseAndContraindicationChecker().check_all(meds, diags, vitals) + LabChecks().run(meds, diags, vitals, labs)[0])
    alerts = finalize_alerts(alerts, meds)
    return {"medications_analyzed": len(meds), "total_alerts": len(alerts), "alerts": [a.model_dump() for a in alerts]}


@router.get("/drugs/rxnav")
def rxnav_live_lookup(name: str = Query(..., min_length=2), p: Principal = Depends(require_roles(*ANY_USER))):
    res = rxnav_client.lookup_drug(name, tenant_id=p.tenant_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"Drug '{name}' not found.")
    return res


# ------------------------------------------------------------------ audit
@router.get("/audit/logs")
def get_audit_trail_records(limit: int = 50, p: Principal = Depends(require_roles("auditor", "admin"))):
    records = audit_logger.read_records()
    integrity = audit_logger.verify_integrity_detailed()
    anchor_check = None
    if settings.AUDIT_ANCHOR_FILE:                         # H3: chain head also checked against outside copies
        from src.audit import anchor
        v = anchor.verify_anchors(logger=audit_logger)
        anchor_check = {k: v[k] for k in ("valid", "anchors_checked", "problems")}
    return {"total_records": len(records), "chain_integrity_verified": integrity["valid"],
            "integrity_detail": integrity, "anchor_check": anchor_check, "recent_entries": records[-limit:]}


# ------------------------------------------------------------------ de-identification (D3)
class DeidRequest(BaseModel):
    text: str


class RestoreRequest(BaseModel):
    deidentified_text: str
    map_id: str


@router.post("/deid/mask")
def mask_phi_endpoint(req: DeidRequest, p: Principal = Depends(require_roles(*CLINICAL))):
    """Masks detected PHI. The reversible map is stored encrypted; only its id is returned."""
    res = deidentifier.mask_phi(req.text)
    map_id = f"map-{uuid.uuid4().hex[:16]}"
    with session() as s:
        s.add(DeidMap(id=map_id, tenant_id=p.tenant_id, created_by=p.username,
                      map_enc=fernet().encrypt(json.dumps(res.surrogate_map).encode()).decode()))
        s.commit()
    audit_logger.log_event("DEID_MASK", None, {"map_id": map_id, "categories": sorted({s.category for s in res.spans}),
                                               "engine": res.engine}, user_id=p.username)
    return {"deidentified_text": res.deidentified_text, "map_id": map_id, "engine": res.engine,
            "categories_found": sorted({s.category for s in res.spans}), "validation_status": VALIDATION_STATUS,
            "coverage": SAFE_HARBOR_COVERAGE}


@router.post("/deid/restore")
def restore_phi_endpoint(req: RestoreRequest, p: Principal = Depends(require_roles("doctor", "admin"))):
    """Re-identification for authorised clinicians only (same tenant); always audited."""
    with session() as s:
        row = s.get(DeidMap, req.map_id)
    if row is None or row.tenant_id != p.tenant_id:
        raise HTTPException(status_code=404, detail="map not found")
    surrogate = json.loads(fernet().decrypt(row.map_enc.encode()))
    audit_logger.log_event("DEID_RESTORE", None, {"map_id": req.map_id}, user_id=p.username)
    return {"restored_text": deidentifier.restore_phi(req.deidentified_text, surrogate)}


@router.get("/deid/coverage")
def deid_coverage(p: Principal = Depends(require_roles(*ANY_USER))):
    return {"validation_status": VALIDATION_STATUS, "coverage": SAFE_HARBOR_COVERAGE}


# ------------------------------------------------------------------ feedback (D6)
@router.post("/feedback")
def record_reviewer_feedback(feedback: FeedbackItem, p: Principal = Depends(require_roles(*REVIEWER_ROLES))):
    _owned(feedback.document_id, p)
    feedback.reviewer_id = p.username
    feedback.reviewer_role = (sorted(set(p.roles) & REVIEWER_ROLES) or ["unknown"])[0]
    res = feedback_store.record_feedback(feedback, tenant_id=p.tenant_id)
    audit_logger.log_event("LEARNING_FEEDBACK_RECORDED", feedback.document_id, res, user_id=p.username)
    return {"status": "success", "feedback_id": res["feedback_id"], "context_deidentified": res["context_deidentified"]}


@router.get("/feedback/stats")
def get_feedback_statistics(p: Principal = Depends(require_roles("coder", "auditor", "admin"))):
    return feedback_store.get_statistics(p.tenant_id)


@router.get("/feedback/dashboard")
def get_feedback_dashboard(weeks: int = 8, p: Principal = Depends(require_roles("coder", "auditor", "admin"))):
    return feedback_store.dashboard(p.tenant_id, weeks=weeks)


@router.get("/feedback/export")
def export_fine_tuning_pairs(p: Principal = Depends(require_roles("auditor", "admin"))):
    data = feedback_store.export_fine_tuning_dataset(p.tenant_id)
    audit_logger.log_event("FEEDBACK_EXPORT", None, {"records": len(data)}, user_id=p.username)
    return {"format": "prompt-completion-jsonl", "deidentified": True, "dataset": data}


# ------------------------------------------------------------------ random audit sampling (F4, FSD M8)
class AuditSampleDecision(BaseModel):
    agrees: bool
    comments: Optional[str] = None


@router.get("/audit-samples")
def list_audit_samples(status: Optional[str] = Query(None, pattern="^(pending|completed)$"),
                       p: Principal = Depends(require_roles("auditor", "admin", "coder", "pharmacist"))):
    return {"tenant_id": p.tenant_id, "samples": audit_sampling.list_samples(p.tenant_id, status)}


@router.get("/audit-samples/stats")
def audit_sample_stats(p: Principal = Depends(require_roles("auditor", "admin", "coder", "pharmacist"))):
    return audit_sampling.stats(p.tenant_id, get_tenant_settings(p.tenant_id).audit_sample_rate)


@router.post("/audit-samples/{doc_id}/complete")
def complete_audit_sample(doc_id: str, req: AuditSampleDecision, p: Principal = Depends(require_roles(*REVIEWER_ROLES))):
    """Second, independent review of a sampled document. Must be a different person."""
    try:
        out = audit_sampling.complete(doc_id, p.tenant_id, p.username, req.agrees, req.comments)
    except audit_sampling.SampleError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
    audit_logger.log_event("AUDIT_SAMPLE_COMPLETED", doc_id, {"agrees": req.agrees, "comments_sha256": _h(req.comments)},
                           user_id=p.username)
    return out


# ------------------------------------------------------------------ admin: tenant config + terminology
@router.get("/monitoring/alerts")
def monitoring_alerts(weeks: int = Query(8, ge=2, le=52), p: Principal = Depends(require_roles("admin", "auditor"))):
    """E3: active monitoring alerts for the caller's tenant (hold/abstention spike, override spike,
    OCR confidence drop, significant routing drift) with the underlying weekly series."""
    d = get_feedback_store().dashboard(p.tenant_id, weeks=weeks)
    keys = ("hold_rate_spike", "override_rate_spike", "ocr_confidence_drift", "routing_drift",
            "hold_rate_by_week", "override_rate_by_week", "ocr_confidence_by_week")
    from src.audit import anchor
    return {"tenant_id": p.tenant_id, "alerts": list(d["alerts"]) + break_glass.alerts(p.tenant_id) + anchor.alerts(),
            "details": {k: d[k] for k in keys}}


@router.get("/admin/config")
def get_admin_config(p: Principal = Depends(require_roles("admin"))):
    return {"tenant_id": p.tenant_id, "tenant": get_tenant_settings(p.tenant_id).model_dump(),
            "global": settings.public_view()}


@router.put("/admin/config")
def put_admin_config(cfg: TenantSettings, p: Principal = Depends(require_roles("admin"))):
    put_tenant_settings(p.tenant_id, cfg, p.username)
    audit_logger.log_event("TENANT_CONFIG_UPDATED", None, {"tenant": p.tenant_id, "config": cfg.model_dump()},
                           user_id=p.username)
    return {"tenant_id": p.tenant_id, "tenant": cfg.model_dump()}


@router.get("/admin/terminology")
def terminology_status(p: Principal = Depends(require_roles("admin", "auditor"))):
    from src.terminology.loader import describe_terminology
    return describe_terminology()


@router.post("/admin/terminology/reload")
def terminology_reload(p: Principal = Depends(require_roles("admin"))):
    from src.terminology.loader import reload_terminology
    result = reload_terminology()
    audit_logger.log_event("TERMINOLOGY_RELOAD", None, {"editions": [
        f"{e['code_system']} {e['edition']}" for e in result["icd"]["editions"]]}, user_id=p.username)
    return result


# ------------------------------------------------------------------ CDS Hooks (EHR service accounts)
@cds_router.get("")
@cds_router.get("/")
def cds_hooks_discovery():
    """Discovery is public per the CDS Hooks specification."""
    return cds_engine.get_discovery().model_dump()


@cds_router.post("/medication-prescribe")
def cds_hooks_medication_prescribe(request: CDSHookRequest, p: Principal = Depends(require_roles("service", *CLINICAL))):
    cards = cds_engine.evaluate_hook(request)
    return {"cards": [c.model_dump() for c in cards]}
