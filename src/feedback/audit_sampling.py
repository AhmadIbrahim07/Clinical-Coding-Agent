"""
Random audit sampling (F4, FSD M8): "5-10% of auto-approved items re-reviewed to detect
automation bias". Nothing in this system is approved without a human, so the sampled population
is the closest equivalent: documents the pipeline routed as "ready for quick approval" that a
reviewer then accepted. Each one is selected with probability audit_sample_rate (tenant setting,
default 5%) using a cryptographic RNG, and queued for a second review by a different person.

The second reviewer records agree / disagree; the disagreement rate is the automation-bias signal.
Comments are stored only as a hash (they can contain PHI); the text goes to the audit log hash too.
"""
from __future__ import annotations

import hashlib
import secrets
from typing import Dict, List, Optional

from sqlalchemy import select

from src.storage.db import AuditSample, session, utcnow


class SampleError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def maybe_sample(document_id: str, tenant_id: str, overall_status: str, action: str, reviewer: str,
                 rate: float) -> bool:
    if action != "accept" or overall_status != "ready_for_quick_approval" or rate <= 0:
        return False
    if secrets.randbelow(1_000_000) >= round(rate * 1_000_000):
        return False
    with session() as s:
        if s.get(AuditSample, document_id) is not None:
            return False
        s.add(AuditSample(document_id=document_id, tenant_id=tenant_id, original_reviewer=reviewer,
                          original_action=action, sample_rate=rate))
        s.commit()
    return True


def _view(a: AuditSample) -> Dict:
    return {"document_id": a.document_id, "status": a.status, "original_reviewer": a.original_reviewer,
            "original_action": a.original_action, "selected_at": a.selected_at.isoformat(),
            "second_reviewer": a.second_reviewer, "agrees": a.agrees,
            "completed_at": a.completed_at.isoformat() if a.completed_at else None}


def list_samples(tenant_id: str, status: Optional[str] = None) -> List[Dict]:
    with session() as s:
        q = select(AuditSample).where(AuditSample.tenant_id == tenant_id)
        if status:
            q = q.where(AuditSample.status == status)
        return [_view(a) for a in s.scalars(q.order_by(AuditSample.selected_at))]


def complete(document_id: str, tenant_id: str, reviewer: str, agrees: bool, comments: Optional[str]) -> Dict:
    with session() as s:
        a = s.get(AuditSample, document_id)
        if a is None or a.tenant_id != tenant_id:
            raise SampleError(404, "No audit sample for this document.")
        if a.status != "pending":
            raise SampleError(409, "This audit sample is already completed.")
        if a.original_reviewer == reviewer:
            raise SampleError(409, "The second review must be done by a different person.")
        a.status, a.second_reviewer, a.agrees, a.completed_at = "completed", reviewer, agrees, utcnow()
        a.comments_sha256 = hashlib.sha256(comments.encode()).hexdigest() if comments else None
        s.commit()
        return _view(a)


def stats(tenant_id: str, rate: float) -> Dict:
    rows = list_samples(tenant_id)
    done = [r for r in rows if r["status"] == "completed"]
    dis = sum(1 for r in done if r["agrees"] is False)
    return {"tenant_id": tenant_id, "sample_rate": rate, "sampled": len(rows), "completed": len(done),
            "pending": len(rows) - len(done), "disagreements": dis,
            "disagreement_rate": round(dis / len(done), 4) if done else None}
