"""
Cross-encoder reranker (docs/adr/0003-reranker.md), behind ICD_RERANKER_ENABLED (default off).

Safety rules under test:
- exact matches (score >= 0.97, exact_*) stay pinned at rank 1;
- a strong lexical top-1 (score >= 0.90) stays at rank 1 (user decision 2026-12-05: prevents
  K50.90 -> K50.914 "with abscess"-type promotions);
- codes only the embedding channel found keep confidence <= 0.85 (always needs_review), even at rank 1;
- for embedding-only codes the 0.60 cut-off applies to the reranker-calibrated score (threshold T);
- the rerank score is stored as a confidence feature and does not change lexical confidences;
- model not downloaded -> honest status, results identical to flag off, no exception.
"""
import math

import numpy as np
import pytest

from src.coding import cross_encoder, hybrid
from src.coding.cross_encoder import CrossEncoderReranker, rerank_order, reranked_score
from src.config import settings
from src.schemas.canonical import AssertionType, CodedDiagnosis, CodingStatus
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM store")
logit = lambda p: math.log(p / (1 - p))


def _c(code, score, mt):
    return {"code": code, "title": code, "score": score, "match_type": mt, "billable": True}


# ------------------------------------------------------------------ rename
def test_combination_resolver_rename_keeps_the_alias():
    from src.coding.reranker import CombinationResolver, ICDReranker
    assert ICDReranker is CombinationResolver
    r = ICDReranker()
    assert hasattr(r, "resolve_combinations") and hasattr(r, "rerank_and_resolve_combinations")


# ------------------------------------------------------------------ ordering and scores (pure)
def test_exact_match_stays_pinned():
    pool = [_c("I10", 1.0, "exact_title"), _c("I11.9", 0.80, "fts_title"), _c("R03.0", 0.70, "embedding")]
    out = rerank_order(pool, {"I10": 0.1, "I11.9": 0.5, "R03.0": 0.99}, min_score=0.5)
    assert out[0]["code"] == "I10"


def test_strong_lexical_top1_stays_pinned_weak_one_does_not():
    strong = [_c("K50.90", 0.90, "fts_inclusion"), _c("K50.914", 0.80, "fts_title")]
    out = rerank_order(strong, {"K50.90": 0.2, "K50.914": 0.95}, min_score=0.5)
    assert out[0]["code"] == "K50.90"
    weak = [_c("A", 0.85, "fts_title"), _c("B", 0.70, "fts_title")]
    out = rerank_order(weak, {"A": 0.2, "B": 0.95}, min_score=0.5)
    assert [c["code"] for c in out] == ["B", "A"]
    assert out[0]["score"] == 0.70 and out[1]["score"] == 0.85        # lexical scores are not changed


def test_embedding_only_code_can_reach_rank1_but_keeps_max_085():
    pool = [_c("A", 0.65, "fts_title"), _c("E11.9", 0.40, "embedding")]
    out = rerank_order(pool, {"A": 0.1, "E11.9": 0.999}, min_score=0.5)
    assert out[0]["code"] == "E11.9" and out[0]["score"] <= 0.85 and out[0]["score"] >= 0.60
    assert out[0]["rerank"] == pytest.approx(0.999)


def test_embedding_only_cutoff_uses_the_reranker_threshold():
    assert reranked_score(0.5, min_score=0.5) == pytest.approx(0.60)
    assert reranked_score(1.0, min_score=0.5) == pytest.approx(0.85)
    assert reranked_score(0.75, min_score=0.5) == pytest.approx(0.725)
    assert reranked_score(0.49, min_score=0.5) < 0.60
    assert reranked_score(1.0, min_score=0.0) < 0.90                       # never auto-confirmed


# ------------------------------------------------------------------ fakes
class FakeScorer:
    """logit per (query, code) from a table keyed by code substring in the document text."""
    def __init__(self, prefs):
        self.prefs = prefs

    def __call__(self, query, docs):
        out = []
        for d in docs:
            p = next((v for k, v in self.prefs.items() if d.startswith(k + "|")), 0.05)
            out.append(logit(p))
        return out


def _fy27():
    return next(e for e in get_icd_catalog().editions if e.edition == "FY2027")


def _diag(text):
    return CodedDiagnosis(documented_text=text, assertion=AssertionType.PRESENT)


def _install(monkeypatch, scorer, doc_text=lambda cat, code: f"{code}|text"):
    rr = CrossEncoderReranker(enabled=True, scorer=scorer, doc_text=doc_text)
    monkeypatch.setattr(settings, "ICD_RERANKER_ENABLED", True)
    monkeypatch.setattr(cross_encoder, "_SHARED", rr)
    return rr


# ------------------------------------------------------------------ pipeline integration (store)
@store
def test_k50_regression_strong_lexical_top1_is_not_replaced(monkeypatch):
    from src.coding.retriever import ICDRetriever
    cat = _fy27()
    off = ICDRetriever().retrieve_for_diagnosis(_diag("Crohn's disease"), catalog=cat)
    _install(monkeypatch, FakeScorer({"K50.914": 0.99}))
    on = ICDRetriever().retrieve_for_diagnosis(_diag("Crohn's disease"), catalog=cat)
    assert off[0].code == "K50.90" and on[0].code == "K50.90"


@store
def test_embedding_only_code_at_rank1_stays_needs_review(tmp_path, monkeypatch):
    from src.coding.retriever import ICDRetriever
    from tests.test_coding_embeddings import FakeEncoder, _write_index
    cat = _fy27()
    _write_index(tmp_path, cat, ["G35.D"], [[1, 0, 0, 0]])
    er = hybrid.EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({"zzq unknown words": [1, 0, 0, 0]}))
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", True)
    monkeypatch.setattr(hybrid, "_SHARED", er)
    _install(monkeypatch, FakeScorer({"G35.D": 0.999}))
    monkeypatch.setattr(settings, "ICD_RERANKER_MIN_SCORE", 0.5)
    cands = ICDRetriever().retrieve_for_diagnosis(_diag("zzq unknown words"), catalog=cat)
    top = cands[0]
    assert top.code == "G35.D"
    assert top.confidence <= 0.85 and top.status == CodingStatus.NEEDS_REVIEW
    assert top.confidence_features["rerank"] == pytest.approx(0.999, abs=1e-3)


@store
def test_rerank_feature_is_stored_and_lexical_confidence_unchanged(monkeypatch):
    from src.coding.retriever import ICDRetriever
    cat = _fy27()
    off = {c.code: c.confidence for c in ICDRetriever().retrieve_for_diagnosis(_diag("essential hypertension"), catalog=cat)}
    _install(monkeypatch, FakeScorer({}))
    on = ICDRetriever().retrieve_for_diagnosis(_diag("essential hypertension"), catalog=cat)
    assert on[0].code == "I10"
    for c in on:
        assert "rerank" in c.confidence_features
        if c.code in off:
            assert c.confidence == off[c.code]


@store
def test_model_not_downloaded_falls_back_to_flag_off(monkeypatch):
    from src.coding.retriever import ICDRetriever
    cat = _fy27()
    off = [(c.code, c.confidence) for c in ICDRetriever().retrieve_for_diagnosis(_diag("kidneys failing"), catalog=cat)]
    rr = CrossEncoderReranker(enabled=True, model_name="nobody/not-a-real-reranker")
    monkeypatch.setattr(settings, "ICD_RERANKER_ENABLED", True)
    monkeypatch.setattr(cross_encoder, "_SHARED", rr)
    on = [(c.code, c.confidence) for c in ICDRetriever().retrieve_for_diagnosis(_diag("kidneys failing"), catalog=cat)]
    assert not rr.available()
    assert "not downloaded" in rr.status() or "not loadable" in rr.status()
    assert on == off


def test_flag_off_reports_not_configured():
    rr = CrossEncoderReranker(enabled=False)
    assert not rr.available() and "not configured" in rr.status()


def test_disk_cache_refused_in_production(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "ICD_RERANKER_CACHE_PATH", tmp_path / "cache.json")
    rr = CrossEncoderReranker(enabled=True, scorer=FakeScorer({}))
    assert rr.cache_path is None


@store
def test_enriched_document_text_contains_index_terms():
    from src.coding.cross_encoder import code_document
    cat = _fy27()
    enriched = code_document(cat, "N19", "enriched")
    assert enriched.startswith("Unspecified kidney failure") and "kidney" in enriched.lower() and "Uremia" in enriched
    assert code_document(cat, "N19", "title") == "Unspecified kidney failure"


# ------------------------------------------------------------------ real model (local only)
def _cached(model_fragment: str) -> bool:
    from pathlib import Path
    return any(model_fragment.lower() in str(p).lower() for p in Path(settings.ICD_EMBEDDING_CACHE_DIR).glob("*"))


@pytest.mark.skipif(not _cached("ms-marco-MiniLM-L-6-v2"), reason="reranker model not downloaded")
def test_real_minilm_prefers_the_matching_code():
    rr = CrossEncoderReranker(enabled=True, model_name="Xenova/ms-marco-MiniLM-L-6-v2")
    s = rr.score("high blood pressure", ["Essential (primary) hypertension; high blood pressure", "Fracture of femur"])
    assert s[0] > s[1]
