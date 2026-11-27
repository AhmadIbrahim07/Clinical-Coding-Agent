"""
FHIR R4 REST push of approved results (G4; client decision 2026-11-25 "FHIR R4 REST push first").

BR-030: nothing is written to a system of record before explicit human approval. A push is queued
only when a reviewer accepts a document, and only while FHIR_PUSH_ENABLED is on.

The transaction Bundle is derived from the review-time result (build_fhir_bundle) and adapted for
writing into an EHR:
- Patients and encounters are never created. References point at the EHR's own records:
  "Patient/<id>" as received (FHIR intake), or a conditional reference
  "Patient?identifier=<FHIR_PATIENT_IDENTIFIER_SYSTEM>|<mrn>". No usable patient reference ->
  nothing is sent (failed: no_patient_reference). An unknown encounter is simply left out.
- Approved diagnoses are verificationStatus=confirmed; every resource is tagged human-reviewed and
  the Provenance names the reviewer. Medications stay status=draft / intent=proposal: this system
  documents and checks prescriptions, it never places orders.
- Each resource gets a stable identifier (urn:clinical-agent:resource|<document>:<type>:<key>) and
  is sent as a conditional create (ifNoneExist), so a retry after a lost response does not
  duplicate data. fullUrls are fresh urn:uuid UUIDs, as the transaction rules require.
- Retries: 5xx / 408 / 429 / network errors back off exponentially, then dead-letter. Other 4xx
  responses fail without retry (the request needs fixing). Every attempt is audited with status
  codes and counts only.
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from datetime import timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from sqlalchemy import select

from src.config import settings
from src.storage.db import Document, FhirPush, Review, session, utcnow

ID_SYSTEM = "urn:clinical-agent:resource"
_transport = None                                   # tests inject httpx.MockTransport
_FHIR_ID = re.compile(r"^(Patient|Encounter)/[A-Za-z0-9\-.]{1,64}$")
RETRYABLE = {408, 429}


class PushBlocked(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _ref(kind: str, value: Optional[str], system: Optional[str]) -> Optional[str]:
    if not value:
        return None
    if _FHIR_ID.match(value) and value.startswith(kind + "/"):
        return value
    if system:
        return f"{kind}?identifier={system}|{value}"
    return None


def _stable_key(res: Dict[str, Any]) -> str:
    rt = res["resourceType"]
    if rt in ("AllergyIntolerance", "Observation"):
        return (res.get("code") or {}).get("text") or res["id"]
    if rt == "CarePlan":
        return "careplan"
    return res["id"]


def _drop_refs(obj: Any, target: str) -> Any:
    """Removes every {"reference": target} (and fields / list items holding only that)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, dict) and v.get("reference") == target:
                continue
            v2 = _drop_refs(v, target)
            if isinstance(v, list) and not v2 and v:
                continue
            if isinstance(v, dict) and not v2 and v:
                continue
            out[k] = v2
        return out
    if isinstance(obj, list):
        return [_drop_refs(i, target) for i in obj if not (isinstance(i, dict) and i.get("reference") == target)]
    return obj


def _replace_refs(obj: Any, mapping: Dict[str, str]) -> Any:
    if isinstance(obj, dict):
        return {k: (mapping.get(v, v) if k == "reference" and isinstance(v, str) else _replace_refs(v, mapping))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_replace_refs(i, mapping) for i in obj]
    return obj


def build_transaction(result, review: Dict[str, Any], patient_ref: Optional[str], encounter_ref: Optional[str],
                      date_of_service: Optional[str]) -> Dict[str, Any]:
    from src.schemas.fhir import build_fhir_bundle
    pat = _ref("Patient", patient_ref, settings.FHIR_PATIENT_IDENTIFIER_SYSTEM)
    if pat is None:
        raise PushBlocked("no_patient_reference")
    enc = _ref("Encounter", encounter_ref, settings.FHIR_ENCOUNTER_IDENTIFIER_SYSTEM)
    pid, eid = "local-patient", "local-encounter"
    coll = build_fhir_bundle(result, patient_id=pid, encounter_id=eid, date_of_service=date_of_service)
    local_pat, local_enc = f"urn:uuid:patient-{pid}", f"urn:uuid:encounter-{eid}"

    entries = [copy.deepcopy(e) for e in coll["entry"]
               if e["resource"]["resourceType"] not in ("Patient", "Encounter")]
    mapping = {e["fullUrl"]: f"urn:uuid:{uuid.uuid4()}" for e in entries}
    mapping[local_pat] = pat
    if enc:
        mapping[local_enc] = enc
    reviewed_tag = {"tag": [{"system": "urn:clinical-agent:review", "code": "human-reviewed",
                             "display": f"AI-assisted; approved by {review['reviewer_role']}"}]}
    out = []
    for e in entries:
        res = e["resource"]
        if not enc:
            res = _drop_refs(res, local_enc)
        rt = res["resourceType"]
        res["meta"] = copy.deepcopy(reviewed_tag)
        if rt == "Condition":
            res["verificationStatus"] = {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status", "code": "confirmed",
                "display": "Confirmed"}]}
        elif rt in ("Observation", "DetectedIssue"):
            res["status"] = "final"
        elif rt == "DocumentReference":
            res["docStatus"] = "final"
        elif rt == "Provenance":
            res["target"] = [{"reference": x["fullUrl"]} for x in entries if x["resource"]["resourceType"] != "Provenance"]
            res["recorded"] = review["created_at"]
            res["activity"] = {"text": f"Reviewed and approved ({review['action']}) by a human reviewer"}
            res["agent"].append({"type": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/provenance-participant-type", "code": "verifier",
                "display": "Verifier"}]}, "who": {"display": f"{review['reviewer_role']}:{review['reviewer_id']}"}})
            res.pop("signature", None)
        request: Dict[str, Any] = {"method": "POST", "url": rt}
        if rt != "Provenance":                          # Provenance has no identifier element
            key = f"{result.document_id}:{rt}:{_stable_key(res)}"
            res["identifier"] = [{"system": ID_SYSTEM, "value": key}] + \
                [i for i in res.get("identifier", []) if i.get("system") != ID_SYSTEM]
            request["ifNoneExist"] = f"identifier={ID_SYSTEM}|{quote(key, safe=':')}"
        res.pop("id", None)
        out.append({"fullUrl": mapping[e["fullUrl"]], "resource": res, "request": request})
    out = _replace_refs(out, mapping)
    return {"resourceType": "Bundle", "type": "transaction", **({"meta": coll["meta"]} if "meta" in coll else {}),
            "entry": out}


class FhirPushService:
    def __init__(self):
        self._token: Optional[Tuple[str, float]] = None

    # ------------------------------------------------------------------ queue
    def enqueue(self, document_id: str, tenant_id: str, review_id: Optional[int] = None) -> None:
        if settings.DEMO_MODE:                       # public demo: nothing ever leaves for an EHR
            return
        with session() as s:
            row = s.get(FhirPush, document_id)
            if row is None:
                row = FhirPush(document_id=document_id, tenant_id=tenant_id)
                s.add(row)
            row.status, row.attempts, row.next_run_at, row.error, row.review_id = "queued", 0, utcnow(), None, review_id
            s.commit()

    def status(self, document_id: str) -> Dict[str, Any]:
        with session() as s:
            row = s.get(FhirPush, document_id)
            if row is None:
                return {"document_id": document_id, "status": "not_queued"}
            return {"document_id": document_id, "status": row.status, "attempts": row.attempts,
                    "last_http_status": row.last_http_status, "error": row.error,
                    "queued_at": row.queued_at.isoformat(), "sent_at": row.sent_at.isoformat() if row.sent_at else None,
                    "server_locations": json.loads(row.server_locations_json) if row.server_locations_json else []}

    def process_due(self) -> int:
        with session() as s:
            due = [r.document_id for r in s.scalars(select(FhirPush).where(
                FhirPush.status.in_(("queued", "retry")), FhirPush.next_run_at <= utcnow()))]
        for d in due:
            self.process(d)
        return len(due)

    # ------------------------------------------------------------------ send
    def _auth_header(self) -> Dict[str, str]:
        import httpx
        mode = settings.FHIR_PUSH_AUTH
        if mode == "bearer":
            return {"Authorization": f"Bearer {settings.FHIR_PUSH_TOKEN}"}
        if mode == "client_credentials":
            if self._token is None or self._token[1] < time.time() + 30:
                data = {"grant_type": "client_credentials", "client_id": settings.FHIR_PUSH_CLIENT_ID,
                        "client_secret": settings.FHIR_PUSH_CLIENT_SECRET}
                if settings.FHIR_PUSH_SCOPE:
                    data["scope"] = settings.FHIR_PUSH_SCOPE
                with httpx.Client(transport=_transport, timeout=settings.FHIR_PUSH_TIMEOUT_SECONDS) as c:
                    r = c.post(settings.FHIR_PUSH_TOKEN_URL, data=data)
                if r.status_code != 200:
                    raise PushBlocked("token_request_failed")
                body = r.json()
                self._token = (body["access_token"], time.time() + float(body.get("expires_in", 300)))
            return {"Authorization": f"Bearer {self._token[0]}"}
        return {}

    def process(self, document_id: str) -> str:
        if settings.DEMO_MODE:
            return "disabled_in_demo"
        import httpx
        from src.audit.logger import get_audit_logger
        from src.schemas.canonical import PipelineResult
        audit = get_audit_logger()
        with session() as s:
            row = s.get(FhirPush, document_id)
            doc = s.get(Document, document_id)
            rv = s.scalar(select(Review).where(Review.document_id == document_id).order_by(Review.id.desc()).limit(1))
        if row is None or row.status not in ("queued", "retry"):
            return row.status if row else "not_queued"
        http_status, error, locations = None, None, []
        try:
            if doc is None or not doc.result_json:
                raise PushBlocked("no_result")
            if rv is None or rv.action != "accept":
                raise PushBlocked("not_approved")                        # BR-030
            # FHIR instant needs a time zone; databases may hand back naive UTC timestamps
            created = rv.created_at if rv.created_at.tzinfo else rv.created_at.replace(tzinfo=timezone.utc)
            review = {"action": rv.action, "reviewer_role": rv.reviewer_role, "reviewer_id": rv.reviewer_id,
                      "created_at": created.isoformat().replace("+00:00", "Z")}
            bundle = build_transaction(PipelineResult.model_validate_json(doc.result_json), review,
                                       doc.patient_ref, doc.encounter_ref, doc.date_of_service)
            headers = {"Content-Type": "application/fhir+json", "Accept": "application/fhir+json", **self._auth_header()}
            with httpx.Client(transport=_transport, timeout=settings.FHIR_PUSH_TIMEOUT_SECONDS) as c:
                r = c.post(settings.FHIR_PUSH_BASE_URL.rstrip("/"), content=json.dumps(bundle), headers=headers)
            http_status = r.status_code
            if 200 <= r.status_code < 300:
                locations = [e.get("response", {}).get("location") for e in r.json().get("entry", [])]
                outcome = "sent"
            elif r.status_code >= 500 or r.status_code in RETRYABLE:
                outcome, error = "retry", f"http_{r.status_code}"
            else:
                outcome, error = "failed", f"http_{r.status_code}"
        except PushBlocked as e:
            outcome, error = "failed", e.code
        except Exception as e:                                           # network / timeout / bad JSON
            outcome, error = "retry", type(e).__name__
        with session() as s:
            row = s.get(FhirPush, document_id)
            row.attempts += 1
            row.last_http_status, row.error = http_status, error
            if outcome == "sent":
                row.status, row.sent_at = "sent", utcnow()
                row.server_locations_json = json.dumps([x for x in locations if x])
            elif outcome == "retry" and row.attempts < settings.FHIR_PUSH_MAX_ATTEMPTS:
                row.status = "retry"
                row.next_run_at = utcnow() + timedelta(seconds=settings.FHIR_PUSH_BACKOFF_SECONDS * 2 ** (row.attempts - 1))
            else:
                row.status = "dead_letter" if outcome == "retry" else "failed"
            final, attempts = row.status, row.attempts
            s.commit()
        audit.log_event("FHIR_PUSH_SENT" if final == "sent" else "FHIR_PUSH_FAILED", document_id,
                        {"status": final, "attempt": attempts, "http_status": http_status, "error": error,
                         "resources_created": len([x for x in locations if x])}, user_id="system:fhir-push")
        return final

    def retry(self, document_id: str) -> str:
        with session() as s:
            row = s.get(FhirPush, document_id)
            if row is None:
                return "not_queued"
            row.status, row.attempts, row.next_run_at, row.error = "queued", 0, utcnow(), None
            s.commit()
        return self.process(document_id)


_service: Optional[FhirPushService] = None


def service() -> FhirPushService:
    global _service
    if _service is None:
        _service = FhirPushService()
    return _service
