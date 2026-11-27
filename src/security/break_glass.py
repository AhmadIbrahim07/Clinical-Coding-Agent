"""
Break-glass access (G5; client decision 2026-11-25: "single patient/document, authorised roles,
mandatory reason, extra audit entry, compliance alert, auto-expiry").

Restriction: an admin marks a patient (restricted_patients) or a single document
(documents.restricted). A restricted record is closed to everyone except the clinician who
submitted that document.

Break-glass: a user with a role in BREAK_GLASS_ROLES opens exactly ONE document or ONE patient,
with a reason code and a written justification (>= BREAK_GLASS_MIN_JUSTIFICATION characters).
The grant lasts BREAK_GLASS_MINUTES or until ended. The justification is stored encrypted
(it may contain clinical detail) and is shown only to auditors / admins; the audit log keeps
only its hash. Each grant raises a compliance alert that stays open until an auditor acknowledges
it, and is optionally POSTed to COMPLIANCE_WEBHOOK_URL with ids, roles and times only (no PHI).
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta
from enum import Enum
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from src.config import settings
from src.storage.db import BreakGlassGrant, Document, RestrictedPatient, session, utcnow

_transport = None                                      # tests inject httpx.MockTransport


class Reason(str, Enum):
    EMERGENCY_TREATMENT = "emergency_treatment"
    PATIENT_SAFETY = "patient_safety"
    CONTINUITY_OF_CARE = "continuity_of_care"
    OTHER = "other"


class BreakGlassError(Exception):
    def __init__(self, status: int, detail: Any):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def _aware(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def h(v: Optional[str]) -> Optional[str]:
    return hashlib.sha256(v.encode()).hexdigest() if v else None


# ------------------------------------------------------------------ restriction
def restricted_patients(tenant_id: str) -> set:
    with session() as s:
        return {r.patient_ref for r in s.scalars(select(RestrictedPatient).where(RestrictedPatient.tenant_id == tenant_id))}


def is_restricted(doc: Document, patients: Optional[set] = None) -> bool:
    if doc.restricted:
        return True
    if not doc.patient_ref:
        return False
    return doc.patient_ref in (patients if patients is not None else restricted_patients(doc.tenant_id))


def restrict_patient(tenant_id: str, patient_ref: str, by: str, on: bool = True) -> None:
    with session() as s:
        row = s.get(RestrictedPatient, (tenant_id, patient_ref))
        if on and row is None:
            s.add(RestrictedPatient(tenant_id=tenant_id, patient_ref=patient_ref, created_by=by))
        elif not on and row is not None:
            s.delete(row)
        s.commit()


def restrict_document(document_id: str, on: bool) -> None:
    with session() as s:
        d = s.get(Document, document_id)
        d.restricted = on
        s.commit()


# ------------------------------------------------------------------ grants
def active_grant(doc: Document, username: str) -> Optional[BreakGlassGrant]:
    now = utcnow()
    with session() as s:
        for g in s.scalars(select(BreakGlassGrant).where(BreakGlassGrant.tenant_id == doc.tenant_id,
                                                         BreakGlassGrant.username == username,
                                                         BreakGlassGrant.ended_at.is_(None))):
            if _aware(g.expires_at) <= now:
                continue
            if (g.scope == "document" and g.document_id == doc.id) or \
                    (g.scope == "patient" and doc.patient_ref and g.patient_ref == doc.patient_ref):
                return g
    return None


def access(doc: Document, username: str, roles: List[str]) -> Optional[BreakGlassGrant]:
    """None when access is normal; the grant when access is under break-glass. Raises 403 otherwise."""
    if not is_restricted(doc) or doc.submitted_by == username:
        return None
    g = active_grant(doc, username)
    if g is None:
        raise BreakGlassError(403, {"error": "restricted",
                                    "break_glass_available": bool(set(roles) & set(settings.BREAK_GLASS_ROLES))})
    return g


def grant(tenant_id: str, username: str, roles: List[str], document_id: Optional[str], patient_ref: Optional[str],
          reason: Reason, justification: str) -> BreakGlassGrant:
    from src.auth.security import fernet
    allowed = sorted(set(roles) & set(settings.BREAK_GLASS_ROLES))
    if not allowed:
        raise BreakGlassError(403, "Your role is not authorised for break-glass access.")
    if bool(document_id) == bool(patient_ref):
        raise BreakGlassError(422, "Give exactly one of document_id or patient_ref.")
    if len((justification or "").strip()) < settings.BREAK_GLASS_MIN_JUSTIFICATION:
        raise BreakGlassError(422, f"The justification must be at least {settings.BREAK_GLASS_MIN_JUSTIFICATION} characters.")
    with session() as s:
        if document_id:
            d = s.get(Document, document_id)
            if d is None or d.tenant_id != tenant_id:
                raise BreakGlassError(404, "Document not found.")
        g = BreakGlassGrant(id=f"bg-{uuid.uuid4().hex[:16]}", tenant_id=tenant_id, username=username, role=allowed[0],
                            scope="document" if document_id else "patient", document_id=document_id,
                            patient_ref=patient_ref, reason_code=reason.value,
                            justification_enc=fernet().encrypt(justification.strip().encode()).decode(),
                            expires_at=utcnow() + timedelta(minutes=settings.BREAK_GLASS_MINUTES))
        s.add(g)
        s.commit()
        s.refresh(g)
        s.expunge(g)
    _notify(g)
    return g


def end(grant_id: str, tenant_id: str, username: str) -> None:
    with session() as s:
        g = s.get(BreakGlassGrant, grant_id)
        if g is None or g.tenant_id != tenant_id or g.username != username:
            raise BreakGlassError(404, "Grant not found.")
        g.ended_at = g.ended_at or utcnow()
        s.commit()


def acknowledge(grant_id: str, tenant_id: str, by: str) -> None:
    with session() as s:
        g = s.get(BreakGlassGrant, grant_id)
        if g is None or g.tenant_id != tenant_id:
            raise BreakGlassError(404, "Grant not found.")
        g.acknowledged_by, g.acknowledged_at = by, utcnow()
        s.commit()


def view(g: BreakGlassGrant, with_justification: bool = False) -> Dict[str, Any]:
    now = utcnow()
    out = {"grant_id": g.id, "username": g.username, "role": g.role, "scope": g.scope, "document_id": g.document_id,
           "patient_ref": g.patient_ref, "reason_code": g.reason_code, "created_at": _aware(g.created_at).isoformat(),
           "expires_at": _aware(g.expires_at).isoformat(),
           "active": g.ended_at is None and _aware(g.expires_at) > now,
           "acknowledged_by": g.acknowledged_by}
    if with_justification:
        from src.auth.security import fernet
        out["justification"] = fernet().decrypt(g.justification_enc.encode()).decode()
    return out


def list_grants(tenant_id: str) -> List[Dict[str, Any]]:
    with session() as s:
        return [view(g, with_justification=True) for g in s.scalars(
            select(BreakGlassGrant).where(BreakGlassGrant.tenant_id == tenant_id).order_by(BreakGlassGrant.created_at.desc()))]


def alerts(tenant_id: str) -> List[Dict[str, Any]]:
    """Open compliance alerts: every grant not yet acknowledged by an auditor."""
    with session() as s:
        rows = list(s.scalars(select(BreakGlassGrant).where(BreakGlassGrant.tenant_id == tenant_id,
                                                            BreakGlassGrant.acknowledged_at.is_(None))))
    return [{"type": "break_glass", "severity": "high", "grant_id": g.id, "username": g.username, "role": g.role,
             "scope": g.scope, "reason_code": g.reason_code, "created_at": _aware(g.created_at).isoformat(),
             "message": "Break-glass access used; review the justification and acknowledge."} for g in rows]


def _notify(g: BreakGlassGrant) -> None:
    """Compliance webhook (optional). Ids, roles and times only; failures never block clinical access."""
    if not settings.COMPLIANCE_WEBHOOK_URL:
        return
    import httpx
    payload = {"event": "break_glass_granted", "grant_id": g.id, "tenant_id": g.tenant_id, "username": g.username,
               "role": g.role, "scope": g.scope, "document_id": g.document_id, "reason_code": g.reason_code,
               "created_at": _aware(g.created_at).isoformat(), "expires_at": _aware(g.expires_at).isoformat()}
    try:
        with httpx.Client(transport=_transport, timeout=10) as c:
            c.post(settings.COMPLIANCE_WEBHOOK_URL, json=payload)
    except Exception:
        pass                                           # the monitoring alert remains the record
