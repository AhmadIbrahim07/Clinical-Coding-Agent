"""
Pharmacist review queue for knowledge candidates (Phase I4; client decision 2026-11-26).

- import_candidates(): candidates from src/knowledge/extract.py become `pending` rows. Same key +
  same evidence = no-op; a pending row is refreshed in place; a decided row whose source changed
  gets a new pending version (`supersedes_id`); the decided one stays in force until then.
- decide(): only an active registered reviewer holding the pharmacist role may approve or reject.
  Values are validated per kind; ICD-10-CM prefixes must exist in the loaded edition (closed set).
  Approving a candidate that has no proposed value requires an explicit value (abstain over guess).
- complete_drug(): the pharmacist declares a drug's review complete; refused while items are pending.
- signoff_file(): sign-off of a curated JSON file, bound to its SHA-256.
Every decision is written to the audit chain (ids and hashes).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, or_, select

from src.config import settings
from src.knowledge.extract import candidate_key
from src.storage.db import KbCandidate, KbDrugCoverage, KbFileSignoff, KbReviewer, session

CURATED_FILES = ("ddi_rules.json", "contraindications.json", "allergy_cross_reactivity.json", "clinical_checks.json",
                 "lab_rules.json", "lab_analytes.json")
_KNOWLEDGE_DIR_FILES = ("clinical_checks.json", "lab_rules.json", "lab_analytes.json")


class KbError(Exception):
    def __init__(self, status: int, detail: Any):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def curated_path(name: str) -> Path:
    if name not in CURATED_FILES:
        raise KbError(404, f"unknown curated file {name!r}")
    return (settings.KNOWLEDGE_DIR if name in _KNOWLEDGE_DIR_FILES else settings.SAFETY_DIR) / name


def file_sha256(name: str) -> Optional[str]:
    p = curated_path(name)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha(obj: Any) -> str:
    return hashlib.sha256(_canon(obj).encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ value schemas per kind


class _V(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MaxDose(_V):
    max_daily_dose_mg: float = Field(gt=0, le=100000)
    route: Optional[str] = None
    population: Literal["adult"] = "adult"


class Renal(_V):
    threshold: float = Field(gt=0, le=200)
    measure: Literal["egfr", "crcl"]
    apply_to_egfr: bool


class Ddi(_V):
    severity: Literal["contraindicated", "major", "moderate", "minor"]
    message: str = Field(min_length=10, max_length=1000)


class Contraindication(_V):
    condition: str = Field(min_length=2, max_length=200)
    condition_terms: List[str] = Field(min_length=1)
    icd10cm_prefixes: List[str] = []
    severity: Literal["contraindicated", "major", "moderate"]
    message: str = Field(min_length=10, max_length=1000)

    @field_validator("condition_terms")
    @classmethod
    def _terms(cls, v):
        v = [t.strip() for t in v if t and t.strip()]
        if not v:
            raise ValueError("at least one condition term is required")
        return v


class Indication(_V):
    indication: str = Field(min_length=2, max_length=200)
    terms: List[str] = Field(min_length=1)


class Population(_V):
    severity: Literal["none", "moderate", "major", "contraindicated"]
    text: str = Field(min_length=5, max_length=1000)


KIND_MODELS = {"max_daily_dose": MaxDose, "renal": Renal, "ddi": Ddi, "contraindication": Contraindication,
               "indication": Indication, "pregnancy": Population, "lactation": Population}


def validate_value(kind: str, value: Dict[str, Any]) -> Dict[str, Any]:
    model = KIND_MODELS.get(kind)
    if model is None:
        raise KbError(422, f"unknown kind {kind!r}")
    try:
        v = model.model_validate(value).model_dump()
    except ValidationError as e:
        raise KbError(422, {"error": "invalid_value", "kind": kind,
                            "problems": [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]})
    if kind == "contraindication" and v["icd10cm_prefixes"]:
        from src.terminology.loader import get_icd_catalog
        icd = get_icd_catalog().current
        unknown = [p for p in v["icd10cm_prefixes"] if not icd.get_code(p.strip().upper())]
        if unknown:
            raise KbError(422, {"error": "unknown_icd_codes", "codes": unknown,
                                "message": "ICD-10-CM prefixes must exist in the loaded edition (closed set)."})
        v["icd10cm_prefixes"] = [p.strip().upper() for p in v["icd10cm_prefixes"]]
    return v


# ------------------------------------------------------------------ helpers


def _reviewer_dict(r: KbReviewer) -> Dict[str, Any]:
    return {"username": r.username, "full_name": r.full_name, "license_state": r.license_state,
            "license_number": r.license_number, "active": r.active}


def _require_reviewer(s, username: str, roles: Iterable[str]) -> KbReviewer:
    if "pharmacist" not in set(roles):
        raise KbError(403, "knowledge decisions need the pharmacist role")
    r = s.get(KbReviewer, username)
    if r is None or not r.active:
        raise KbError(403, "you are not registered as an active knowledge reviewer (ask an admin)")
    return r


def to_dict(c: KbCandidate) -> Dict[str, Any]:
    return {"id": c.id, "key": c.key, "kind": c.kind, "drug_rxcui": c.drug_rxcui, "drug_name": c.drug_name,
            "other_rxcui": c.other_rxcui, "subject": c.subject, "context": json.loads(c.context_json or "{}"),
            "proposed": json.loads(c.proposed_json) if c.proposed_json else None,
            "options": json.loads(c.options_json or "[]"), "evidence": json.loads(c.evidence_json or "[]"),
            "note": c.note, "status": c.status, "supersedes_id": c.supersedes_id, "import_batch": c.import_batch,
            "imported_at": c.imported_at.isoformat() if c.imported_at else None,
            "final": json.loads(c.final_json) if c.final_json else None, "decided_by": c.decided_by,
            "reviewer": json.loads(c.reviewer_json) if c.reviewer_json else None,
            "decided_at": c.decided_at.isoformat() if c.decided_at else None, "decision_note": c.decision_note}


def _audit(event: str, payload: Dict[str, Any], user: str) -> None:
    from src.audit.logger import get_audit_logger
    get_audit_logger().log_event(event, None, payload, user_id=user)


def _changed() -> None:
    from src.knowledge import runtime
    runtime.invalidate()


# ------------------------------------------------------------------ import


def import_candidates(cands: Iterable[Dict[str, Any]], batch: str) -> Dict[str, int]:
    counts = {"new": 0, "updated": 0, "unchanged": 0, "new_version": 0}
    with session() as s:
        for c in cands:
            key = candidate_key(c)
            ev_sha = _sha({"evidence": c["evidence"], "proposed": c["proposed"], "options": c["options"]})
            current = s.scalars(select(KbCandidate).where(KbCandidate.key == key,
                                                          KbCandidate.status != "superseded")
                                .order_by(KbCandidate.imported_at.desc())).first()
            fields = dict(kind=c["kind"], drug_rxcui=c["drug_rxcui"], drug_name=c["drug_name"].lower(),
                          other_rxcui=(c.get("context") or {}).get("other_rxcui"), subject=c["subject"],
                          context_json=_canon(c.get("context") or {}),
                          proposed_json=_canon(c["proposed"]) if c["proposed"] is not None else None,
                          options_json=_canon(c["options"]), evidence_json=_canon(c["evidence"]),
                          evidence_sha256=ev_sha, note=c.get("note"), import_batch=batch)
            if current is None:
                s.add(KbCandidate(id=uuid.uuid4().hex, key=key, status="pending", imported_at=_now(), **fields))
                counts["new"] += 1
            elif current.evidence_sha256 == ev_sha:
                counts["unchanged"] += 1
            elif current.status == "pending":
                for k, v in fields.items():
                    setattr(current, k, v)
                current.imported_at = _now()
                counts["updated"] += 1
            else:
                s.add(KbCandidate(id=uuid.uuid4().hex, key=key, status="pending", imported_at=_now(),
                                  supersedes_id=current.id, **fields))
                counts["new_version"] += 1
        s.commit()
    _audit("KB_CANDIDATES_IMPORTED", {"batch": batch, **counts}, "SYSTEM")
    _changed()
    return counts


# ------------------------------------------------------------------ queries


def list_candidates(status: Optional[str] = None, drug: Optional[str] = None, kind: Optional[str] = None,
                    limit: int = 50, offset: int = 0) -> Dict[str, Any]:
    with session() as s:
        q = select(KbCandidate)
        if status:
            q = q.where(KbCandidate.status == status)
        if kind:
            q = q.where(KbCandidate.kind == kind)
        if drug:
            d = drug.strip().lower()
            q = q.where(or_(KbCandidate.drug_name == d, KbCandidate.drug_rxcui == d, KbCandidate.other_rxcui == d,
                            KbCandidate.context_json.contains(f'"other_name":"{d}"')))
        total = s.scalar(select(func.count()).select_from(q.subquery()))
        rows = s.scalars(q.order_by(KbCandidate.drug_name, KbCandidate.kind, KbCandidate.subject)
                         .offset(offset).limit(limit))
        return {"total": total, "items": [to_dict(r) for r in rows]}


def get_candidate(cid: str) -> Dict[str, Any]:
    with session() as s:
        c = s.get(KbCandidate, cid)
        if c is None:
            raise KbError(404, "candidate not found")
        return to_dict(c)


def status() -> Dict[str, Any]:
    with session() as s:
        by_status = dict(s.execute(select(KbCandidate.status, func.count()).group_by(KbCandidate.status)).all())
        pending_kind = dict(s.execute(select(KbCandidate.kind, func.count()).where(KbCandidate.status == "pending")
                                      .group_by(KbCandidate.kind)).all())
        covered = s.scalar(select(func.count()).select_from(KbDrugCoverage))
        reviewers = s.scalar(select(func.count()).select_from(KbReviewer).where(KbReviewer.active.is_(True)))
        stale = s.scalar(select(func.count()).select_from(KbCandidate).where(
            KbCandidate.status == "pending", KbCandidate.supersedes_id.is_not(None)))
    return {"knowledge_base_class": settings.KNOWLEDGE_BASE_CLASS, "knowledge_base_name": settings.KNOWLEDGE_BASE_NAME,
            "by_status": {k: by_status.get(k, 0) for k in ("pending", "approved", "rejected", "superseded")},
            "pending_by_kind": pending_kind, "covered_drugs": covered, "active_reviewers": reviewers,
            "pending_source_updates": stale, "files": file_status()}


# ------------------------------------------------------------------ decisions


def decide(cid: str, action: str, value: Optional[Dict[str, Any]], note: Optional[str],
           username: str, roles: Iterable[str]) -> Dict[str, Any]:
    if action not in ("approve", "reject"):
        raise KbError(422, "action must be approve or reject")
    with session() as s:
        reviewer = _require_reviewer(s, username, roles)
        c = s.get(KbCandidate, cid)
        if c is None:
            raise KbError(404, "candidate not found")
        if c.status != "pending":
            raise KbError(409, f"candidate is {c.status}, not pending")
        final = None
        if action == "approve":
            raw = value if value is not None else (json.loads(c.proposed_json) if c.proposed_json else None)
            if raw is None:
                raise KbError(422, {"error": "value_required",
                                    "message": "The source gave no single value; enter the value to approve "
                                               "(see options and evidence) or reject the candidate."})
            final = validate_value(c.kind, raw)
            c.final_json = _canon(final)
        c.status = "approved" if action == "approve" else "rejected"
        c.decided_by, c.decided_at, c.decision_note = username, _now(), note
        c.reviewer_json = _canon(_reviewer_dict(reviewer))
        if c.supersedes_id:
            old = s.get(KbCandidate, c.supersedes_id)
            if old is not None:
                old.status = "superseded"
        s.commit()
        out = to_dict(c)
    _audit("KB_RULE_APPROVED" if action == "approve" else "KB_RULE_REJECTED",
           {"candidate_id": cid, "key": out["key"], "kind": out["kind"], "drug_rxcui": out["drug_rxcui"],
            "value_sha256": _sha(final) if final is not None else None, "supersedes_id": out["supersedes_id"],
            "note_sha256": hashlib.sha256(note.encode()).hexdigest() if note else None}, username)
    _changed()
    return out


def complete_drug(rxcui: str, note: Optional[str], username: str, roles: Iterable[str],
                  name: Optional[str] = None) -> Dict[str, Any]:
    with session() as s:
        _require_reviewer(s, username, roles)
        pending = s.scalar(select(func.count()).select_from(KbCandidate).where(
            KbCandidate.status == "pending", or_(KbCandidate.drug_rxcui == rxcui, KbCandidate.other_rxcui == rxcui)))
        if pending:
            raise KbError(409, {"error": "pending_items", "pending": pending,
                                "message": "Decide every pending item for this drug first."})
        if not name:
            name = s.scalar(select(KbCandidate.drug_name).where(KbCandidate.drug_rxcui == rxcui).limit(1)) or rxcui
        row = s.get(KbDrugCoverage, rxcui) or KbDrugCoverage(rxcui=rxcui, name=name, completed_by=username)
        row.name, row.completed_by, row.completed_at, row.note = name, username, _now(), note
        s.merge(row)
        s.commit()
    _audit("KB_DRUG_REVIEW_COMPLETED", {"rxcui": rxcui}, username)
    _changed()
    return {"rxcui": rxcui, "name": name, "completed_by": username}


def file_status() -> List[Dict[str, Any]]:
    out = []
    with session() as s:
        for f in CURATED_FILES:
            cur = file_sha256(f)
            last = s.scalars(select(KbFileSignoff).where(KbFileSignoff.file == f)
                             .order_by(KbFileSignoff.signed_at.desc())).first()
            st = "missing" if cur is None else ("not_signed" if last is None else
                                                ("signed" if last.sha256 == cur else "changed_since_signoff"))
            out.append({"file": f, "sha256": cur, "status": st,
                        "signed_by": last.signed_by if last else None,
                        "signed_at": last.signed_at.isoformat() if last else None})
    return out


def signoff_file(name: str, username: str, roles: Iterable[str]) -> Dict[str, Any]:
    sha = file_sha256(name)
    if sha is None:
        raise KbError(404, f"{name} not found")
    with session() as s:
        reviewer = _require_reviewer(s, username, roles)
        s.add(KbFileSignoff(file=name, sha256=sha, signed_by=username, reviewer_json=_canon(_reviewer_dict(reviewer))))
        s.commit()
    _audit("KB_FILE_SIGNED", {"file": name, "sha256": sha}, username)
    _changed()
    return {"file": name, "sha256": sha, "status": "signed"}


# ------------------------------------------------------------------ reviewers (admin)


def register_reviewer(username: str, full_name: str, license_state: str, license_number: str,
                      admin: str) -> Dict[str, Any]:
    st = license_state.strip().upper()
    if len(st) != 2 or not st.isalpha():
        raise KbError(422, "license_state must be a two-letter US state code")
    if not license_number.strip() or not full_name.strip():
        raise KbError(422, "full_name and license_number are required")
    from src.storage.db import User
    with session() as s:
        u = s.scalar(select(User).where(User.username == username))
        if u is None:
            raise KbError(404, "user not found")
        roles = json.loads(u.roles) if isinstance(u.roles, str) and u.roles.startswith("[") else \
            [r.strip() for r in str(u.roles).split(",")]
        if "pharmacist" not in roles:
            raise KbError(422, "the user must hold the pharmacist role")
        row = s.get(KbReviewer, username) or KbReviewer(username=username, registered_by=admin)
        row.full_name, row.license_state, row.license_number = full_name.strip(), st, license_number.strip()
        row.active, row.registered_by, row.registered_at = True, admin, _now()
        s.merge(row)
        s.commit()
        out = _reviewer_dict(row)
    _audit("KB_REVIEWER_REGISTERED", {"username": username, "license_state": st}, admin)
    _changed()
    return out


def deactivate_reviewer(username: str, admin: str) -> Dict[str, Any]:
    with session() as s:
        row = s.get(KbReviewer, username)
        if row is None:
            raise KbError(404, "reviewer not found")
        row.active = False
        s.commit()
        out = _reviewer_dict(row)
    _audit("KB_REVIEWER_DEACTIVATED", {"username": username}, admin)
    _changed()
    return out


def list_reviewers() -> List[Dict[str, Any]]:
    with session() as s:
        return [_reviewer_dict(r) for r in s.scalars(select(KbReviewer).order_by(KbReviewer.username))]
