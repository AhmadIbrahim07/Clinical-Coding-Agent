"""
Knowledge review API (Phase I; client decision 2026-11-26).

Pharmacists registered as knowledge reviewers decide candidates; admins register reviewers;
auditors can read. Candidates are imported with `python -m src.knowledge import` (no API).
"""
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from src.auth.service import Principal, require_roles
from src.knowledge import store

router = APIRouter(prefix="/v1")
KB_READERS = ("pharmacist", "admin", "auditor")


def _call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except store.KbError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)


class Decision(BaseModel):
    action: Literal["approve", "reject"]
    value: Optional[Dict[str, Any]] = None
    note: Optional[str] = Field(None, max_length=2000)


class Completion(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)
    name: Optional[str] = Field(None, max_length=200)


class FileSignoff(BaseModel):
    file: str


class ReviewerIn(BaseModel):
    username: str
    full_name: str = Field(min_length=2, max_length=200)
    license_state: str = Field(min_length=2, max_length=2)
    license_number: str = Field(min_length=1, max_length=40)


@router.get("/knowledge/status")
def kb_status(p: Principal = Depends(require_roles(*KB_READERS))):
    return store.status()


@router.get("/knowledge/candidates")
def kb_candidates(status: Optional[str] = Query(None, pattern="^(pending|approved|rejected|superseded)$"),
                  drug: Optional[str] = None, kind: Optional[str] = None,
                  limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                  p: Principal = Depends(require_roles(*KB_READERS))):
    return store.list_candidates(status, drug, kind, limit, offset)


@router.get("/knowledge/candidates/{cid}")
def kb_candidate(cid: str, p: Principal = Depends(require_roles(*KB_READERS))):
    return _call(store.get_candidate, cid)


@router.post("/knowledge/candidates/{cid}/decision")
def kb_decide(cid: str, d: Decision, p: Principal = Depends(require_roles("pharmacist"))):
    return _call(store.decide, cid, d.action, d.value, d.note, p.username, p.roles)


@router.post("/knowledge/drugs/{rxcui}/complete")
def kb_complete(rxcui: str, c: Completion, p: Principal = Depends(require_roles("pharmacist"))):
    return _call(store.complete_drug, rxcui, c.note, p.username, p.roles, c.name)


@router.get("/knowledge/files")
def kb_files(p: Principal = Depends(require_roles(*KB_READERS))):
    return {"files": store.file_status()}


@router.post("/knowledge/files/signoff")
def kb_file_signoff(f: FileSignoff, p: Principal = Depends(require_roles("pharmacist"))):
    return _call(store.signoff_file, f.file, p.username, p.roles)


@router.get("/admin/knowledge/reviewers")
def kb_reviewers(p: Principal = Depends(require_roles("admin", "auditor"))):
    return {"reviewers": store.list_reviewers()}


@router.post("/admin/knowledge/reviewers")
def kb_register(r: ReviewerIn, p: Principal = Depends(require_roles("admin"))):
    return _call(store.register_reviewer, r.username, r.full_name, r.license_state, r.license_number, p.username)


@router.post("/admin/knowledge/reviewers/{username}/deactivate")
def kb_deactivate(username: str, p: Principal = Depends(require_roles("admin"))):
    return _call(store.deactivate_reviewer, username, p.username)
