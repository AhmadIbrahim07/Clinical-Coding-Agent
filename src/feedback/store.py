"""
Reviewer feedback store and governance (D6, BR-033, BR-042).

- Persisted in the relational store (feedback table). Legacy `FeedbackStore(data_file=...)`
  uses an isolated SQLite file at that path (tests / offline tools).
- Reason codes are mandatory and validated (FeedbackReason).
- Context text is DE-IDENTIFIED before storage; raw note text is never stored. Exports are
  built only from the de-identified context and structured values.
- Dashboard: override rates by reason / role / item type, weekly routing mix, hold-rate spike
  detection and a population-stability index (PSI) for routing drift.
"""

import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src.storage.db import Base, Document, Feedback, Review, session as default_session


class FeedbackReason(str, Enum):
    MORE_SPECIFIC_CODE = "MORE_SPECIFIC_CODE"
    MORE_SPECIFIC_LEAF_CODE = "MORE_SPECIFIC_LEAF_CODE"
    MORE_SPECIFIC_COMBINATION_CODE = "MORE_SPECIFIC_COMBINATION_CODE"
    MISSED_COMBINATION = "MISSED_COMBINATION"
    WRONG_CODE = "WRONG_CODE"
    NOT_SUPPORTED_BY_DOCUMENTATION = "NOT_SUPPORTED_BY_DOCUMENTATION"
    MISSED_DIAGNOSIS = "MISSED_DIAGNOSIS"
    ASSERTION_ERROR = "ASSERTION_ERROR"
    SEQUENCING_ERROR = "SEQUENCING_ERROR"
    MEDICATION_PARSE_ERROR = "MEDICATION_PARSE_ERROR"
    DRUG_NORMALIZATION_ERROR = "DRUG_NORMALIZATION_ERROR"
    ALERT_FALSE_POSITIVE = "ALERT_FALSE_POSITIVE"
    ALERT_MISSED = "ALERT_MISSED"
    OFF_LABEL_CLINICAL_JUSTIFICATION = "OFF_LABEL_CLINICAL_JUSTIFICATION"
    OTHER = "OTHER"


class FeedbackItem(BaseModel):
    feedback_id: str = Field(default_factory=lambda: f"fb-{uuid.uuid4().hex[:12]}")
    document_id: str
    reviewer_id: str = "unknown"      # overwritten from the authenticated principal by the API
    reviewer_role: str = "unknown"
    item_type: str                    # diagnosis_code | medication | safety_alert | assertion | sequencing
    original_value: str = Field(max_length=255)
    corrected_value: str = Field(max_length=255)
    reason_code: FeedbackReason
    clinical_notes: Optional[str] = None      # de-identified before storage
    source_text_span: Optional[str] = None    # de-identified before storage
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def _psi(expected: Dict[str, float], actual: Dict[str, float]) -> float:
    from src.feedback.monitoring import psi
    return psi(expected, actual)


class FeedbackStore:
    def __init__(self, data_file: Optional[Path] = None, tenant_id: str = "default_tenant"):
        self.tenant_id = tenant_id
        if data_file is not None:
            p = Path(data_file).with_suffix(".db")
            p.parent.mkdir(parents=True, exist_ok=True)
            eng = create_engine(f"sqlite:///{p.as_posix()}", future=True, poolclass=NullPool)
            Base.metadata.create_all(eng)
            self._session = sessionmaker(bind=eng, expire_on_commit=False, future=True)
            self._own_engine = eng
        else:
            self._session = default_session
            self._own_engine = None
        self._deid = None

    def close(self):
        if self._own_engine is not None:
            self._own_engine.dispose()

    def _deidentify(self, *texts: Optional[str]) -> Optional[str]:
        joined = "\n".join(t for t in texts if t)
        if not joined:
            return None
        if self._deid is None:
            from src.nlp.deid import PHIDeidentifier
            self._deid = PHIDeidentifier()
        return self._deid.mask_phi(joined).deidentified_text

    def record_feedback(self, feedback: FeedbackItem, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        ctx = self._deidentify(feedback.source_text_span, feedback.clinical_notes)
        row = Feedback(id=feedback.feedback_id, document_id=feedback.document_id, tenant_id=tenant_id or self.tenant_id,
                       reviewer_id=feedback.reviewer_id, reviewer_role=feedback.reviewer_role,
                       item_type=feedback.item_type, reason_code=feedback.reason_code.value,
                       original_value=feedback.original_value, corrected_value=feedback.corrected_value,
                       deidentified_context=ctx, created_at=feedback.timestamp)
        with self._session() as s:
            s.add(row)
            s.commit()
        return {"feedback_id": feedback.feedback_id, "document_id": feedback.document_id,
                "reason_code": feedback.reason_code.value, "item_type": feedback.item_type,
                "reviewer_role": feedback.reviewer_role, "context_deidentified": ctx is not None}

    def _rows(self, tenant_id: Optional[str] = None) -> List[Feedback]:
        with self._session() as s:
            q = select(Feedback)
            if tenant_id:
                q = q.where(Feedback.tenant_id == tenant_id)
            return list(s.scalars(q.order_by(Feedback.created_at)))

    def get_statistics(self, tenant_id: Optional[str] = None) -> Dict[str, Any]:
        rows = self._rows(tenant_id)
        return {
            "total_overrides_recorded": len(rows),
            "overrides_by_role": dict(Counter(r.reviewer_role for r in rows)),
            "overrides_by_type": dict(Counter(r.item_type for r in rows)),
            "overrides_by_reason": dict(Counter(r.reason_code for r in rows)),
            "top_corrected_values": Counter(f"{r.original_value} -> {r.corrected_value}" for r in rows).most_common(10),
        }

    def export_fine_tuning_dataset(self, tenant_id: Optional[str] = None) -> List[Dict[str, str]]:
        """De-identified prompt/completion pairs (no raw note text, no reviewer identity)."""
        return [{"prompt": f"Context (de-identified): {r.deidentified_context or ''}\nAI output: {r.original_value}\n"
                           f"Item type: {r.item_type}",
                 "completion": f"{r.corrected_value} (reason: {r.reason_code})"}
                for r in self._rows(tenant_id)]

    def dashboard(self, tenant_id: str, weeks: int = 8) -> Dict[str, Any]:
        """Governance / monitoring view (D6, E3). Counts only; no document text."""
        import json as _json
        from src.feedback import monitoring

        now = datetime.now(timezone.utc)
        since = now - timedelta(weeks=weeks)

        def week(dt: datetime) -> str:
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            y, w, _ = dt.isocalendar()
            return f"{y}-W{w:02d}"

        with default_session() as s:
            docs = list(s.execute(select(Document.received_at, Document.overall_status, Document.ocr_json)
                                  .where(Document.tenant_id == tenant_id, Document.received_at >= since)))
            reviews = list(s.execute(select(Review.created_at, Review.action)
                                     .where(Review.tenant_id == tenant_id, Review.created_at >= since)))
        routing = defaultdict(Counter)
        ocr_conf = defaultdict(list)
        for at, st, ocr in docs:
            routing[week(at)][st or "pending"] += 1
            if ocr:
                try:
                    mc = _json.loads(ocr).get("mean_confidence")
                except ValueError:
                    mc = None
                if mc is not None:
                    ocr_conf[week(at)].append(float(mc))
        weeks_sorted = sorted(routing)
        hold_rates = {w: round(routing[w]["hold_verify_prescriber"] / max(1, sum(routing[w].values())), 3)
                      for w in weeks_sorted}
        spike = monitoring.spike([hold_rates[w] for w in weeks_sorted])
        if spike:
            spike = dict(spike, week=weeks_sorted[-1], hold_rate=spike["current"])

        drift = None
        if len(weeks_sorted) >= 2:
            half = len(weeks_sorted) // 2
            base, recent = Counter(), Counter()
            for w in weeks_sorted[:half]:
                base.update(routing[w])
            for w in weeks_sorted[half:]:
                recent.update(routing[w])
            drift = {"routing_psi": monitoring.psi(base, recent), "routing_kl": monitoring.kl(recent, base),
                     "interpretation": "PSI <0.1 stable, 0.1-0.25 moderate, >0.25 significant drift"}

        fb = self._rows(tenant_id)
        fb_week = Counter(week(r.created_at) for r in fb if (r.created_at if r.created_at.tzinfo else
                                                              r.created_at.replace(tzinfo=timezone.utc)) >= since)
        rev_week = Counter(week(at) for at, _ in reviews)
        rev_weeks = sorted(rev_week)
        override_by_week = {w: round(fb_week.get(w, 0) / rev_week[w], 3) for w in rev_weeks}
        ocr_by_week = {w: round(sum(v) / len(v), 4) for w, v in sorted(ocr_conf.items())}
        reviewed = len(reviews)
        out = {
            "period_weeks": weeks,
            "documents": len(docs),
            "routing_by_week": {w: dict(routing[w]) for w in weeks_sorted},
            "hold_rate_by_week": hold_rates,
            "hold_rate_spike": spike,
            "routing_drift": drift,
            "reviews": reviewed,
            "review_actions": dict(Counter(a for _, a in reviews)),
            "feedback_overrides": len(fb),
            "override_rate_per_review": round(len(fb) / reviewed, 3) if reviewed else None,
            "override_rate_by_week": override_by_week,
            "override_rate_spike": monitoring.spike([override_by_week[w] for w in rev_weeks]),
            "ocr_confidence_by_week": ocr_by_week,
            "ocr_confidence_drift": monitoring.spike(list(ocr_by_week.values()), direction="down"),
            "overrides_by_reason": dict(Counter(r.reason_code for r in fb)),
            "overrides_by_item_type": dict(Counter(r.item_type for r in fb)),
        }
        out["alerts"] = monitoring.weekly_alerts(out)
        return out


_store: Optional[FeedbackStore] = None


def get_feedback_store() -> FeedbackStore:
    global _store
    if _store is None:
        _store = FeedbackStore()
    return _store
