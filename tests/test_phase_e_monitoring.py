"""
Phase E3: monitoring (drift PSI/KL, abstention / override spikes, OCR confidence drift) and a
small load test against the P95 latency targets (BO-6).
"""
import json
import math
import uuid
from datetime import timedelta

import pytest

from src.feedback import monitoring
from src.feedback.store import FeedbackStore
from src.storage.db import Document, Feedback, Review, session, utcnow


def test_kl_and_psi_basics():
    assert monitoring.kl({"a": 50, "b": 50}, {"a": 50, "b": 50}) == pytest.approx(0.0, abs=1e-9)
    # KL(P||Q) with P=(0.9,0.1), Q=(0.5,0.5) = 0.9 ln1.8 + 0.1 ln0.2
    assert monitoring.kl({"a": 9, "b": 1}, {"a": 5, "b": 5}) == pytest.approx(0.9 * math.log(1.8) + 0.1 * math.log(0.2), abs=1e-3)


def test_spike_needs_history_and_a_real_jump():
    assert monitoring.spike([0.1, 0.12]) is None                         # < 3 weeks of history
    flat = monitoring.spike([0.10, 0.11, 0.09, 0.10, 0.10])
    assert flat["alert"] is False
    jump = monitoring.spike([0.10, 0.11, 0.09, 0.10, 0.45])
    assert jump["alert"] is True and jump["current"] == 0.45
    tiny = monitoring.spike([0.10, 0.10, 0.10, 0.10, 0.12])            # > 3 SD but < 5 points
    assert tiny["alert"] is False


@pytest.fixture
def tenant():
    t = f"mon-{uuid.uuid4().hex[:6]}"
    now = utcnow()
    with session() as s:
        for w in range(6, -1, -1):                                       # 7 weeks, oldest first
            at = now - timedelta(weeks=w, hours=1)
            hold_share = 0.6 if w == 0 else 0.1
            conf = 0.80 if w == 0 else 0.96
            for i in range(20):
                did = f"{t}-{w}-{i}"
                status = "hold_verify_prescriber" if i < int(20 * hold_share) else "mandatory_review"
                s.add(Document(id=did, tenant_id=t, sha256=uuid.uuid4().hex + uuid.uuid4().hex, content_type="png",
                               size_bytes=1, status="completed", overall_status=status, received_at=at,
                               ocr_json=json.dumps({"mean_confidence": conf, "source": "ocr", "uncertain_tokens_count": 1})))
                s.add(Review(document_id=did, tenant_id=t, reviewer_id="r", reviewer_role="coder", action="accept",
                             payload_json="{}", created_at=at))
                if w == 0 or i < 2:                                      # override spike in the last week
                    s.add(Feedback(id=f"fb-{did}", document_id=did, tenant_id=t, reviewer_id="r", reviewer_role="coder",
                                   item_type="diagnosis_code", reason_code="WRONG_CODE", original_value="a",
                                   corrected_value="b", created_at=at))
        s.commit()
    return t


def test_dashboard_flags_abstention_override_and_ocr_drift(tenant):
    d = FeedbackStore().dashboard(tenant, weeks=8)
    assert d["hold_rate_spike"]["alert"] is True                        # abstention spike
    assert d["override_rate_spike"]["alert"] is True
    assert d["routing_drift"]["routing_kl"] > 0 and d["routing_drift"]["routing_psi"] > 0.1
    assert d["ocr_confidence_by_week"] and d["ocr_confidence_drift"]["alert"] is True
    assert set(d["alerts"]) >= {"hold_rate_spike", "override_rate_spike", "ocr_confidence_drop"}


def test_monitoring_endpoint_role_and_tenant(tenant):
    from tests.helpers import auth_client
    admin = auth_client(("admin",), username=f"adm-{tenant}", tenant=tenant)
    r = admin.get("/v1/monitoring/alerts")
    assert r.status_code == 200 and "hold_rate_spike" in r.json()["alerts"]
    assert auth_client(("coder",), username=f"cod-{tenant}", tenant=tenant).get("/v1/monitoring/alerts").status_code == 403


# ------------------------------------------------------------------ load test (BO-6)
def test_load_test_p95_within_targets():
    from src.evaluation import loadtest
    rep = loadtest.run(n_text=6, n_scanned=2, concurrency=2)
    assert rep["text"]["n"] == 6 and rep["text"]["errors"] == 0
    assert rep["text"]["p95_seconds"] <= rep["targets"]["text"]
    if rep["scanned"]["n"]:
        assert rep["scanned"]["errors"] == 0 and rep["scanned"]["p95_seconds"] <= rep["targets"]["scanned"]
