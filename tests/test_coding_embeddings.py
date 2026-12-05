"""
Embedding retrieval channel (docs/adr/0001-icd-embedding-index.md, 0002-rrf-fusion-and-scores.md).

- Fusion: the lexical ranking is never reordered; embedding-only codes are appended by cosine
  (fixes the K50.90 -> K50.914 regression). rrf_fuse is kept and tested for later use.
- Flag on but index missing / built for another edition or model -> honest status, lexical fallback
  with results identical to flag off, never an exception.
- Closed set: the channel only returns codes that exist (billable) in the loaded edition.
- Embedding-only scores: per-query margin z; below MIN_Z -> under the 0.60 cut-off; capped at
  0.85 (never auto-confirmed).
- Queries carry the bge query instruction; indexed texts do not.
- A real-model test, skipped unless the model is already in the local cache (always skipped in CI).
"""
import json
from pathlib import Path

import numpy as np
import pytest

from src.coding import hybrid
from src.coding.hybrid import EmbeddingRetriever, append_embedding_only, margin_score, margin_z, rrf_fuse
from src.config import settings
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM store")


# ------------------------------------------------------------------ fusion
def test_rrf_order_on_hand_built_rankings():
    assert rrf_fuse([["A", "B", "C"], ["B", "C", "A"], ["C"]], k=60) == ["C", "B", "A"]
    assert rrf_fuse([["A", "B"], ["B", "A"]], k=60) == ["A", "B"]          # tie broken by code
    # a smaller k rewards rank 1 more: A (rank 1 once) beats B (rank 3 twice) only when k < 1
    assert rrf_fuse([["A", "X", "B"], ["C", "Y", "B"]], k=0)[0] == "A"
    assert rrf_fuse([["A", "X", "B"], ["C", "Y", "B"]], k=60)[0] == "B"


def test_lexical_order_is_kept_and_embedding_only_codes_are_appended_by_cosine():
    lexical = [{"code": "K50.90", "title": "t", "score": 0.98, "match_type": "exact_index"},
               {"code": "K50.914", "title": "t", "score": 0.80, "match_type": "fts_title"}]
    rows = {c: {"code": c, "title": c, "billable": b} for c, b in
            [("K50.90", 1), ("K50.914", 1), ("K51.90", 1), ("K52.9", 1), ("K50", 0)]}
    hits = {"K50.914": (0.95, 6.0), "K51.90": (0.90, 3.5), "K52.9": (0.93, 2.0), "K50": (0.99, 9.0)}
    out = append_embedding_only(lexical, hits, rows.get, limit=10, min_z=3.0, full_z=4.5)
    assert [c["code"] for c in out] == ["K50.90", "K50.914", "K52.9", "K51.90"]   # lexical first, then by cosine
    assert out[1]["score"] == 0.80 and out[1]["match_type"] == "fts_title"        # embedding never raises a lexical score
    assert out[2]["match_type"] == "embedding" and out[2]["score"] < 0.60         # z 2.0 < MIN_Z: cut off later
    assert "K50" not in [c["code"] for c in out]                                  # non-billable never appended


def test_margin_score_mapping_and_cap():
    assert margin_score(3.0, min_z=3.0, full_z=4.5) == pytest.approx(0.60)
    assert margin_score(3.75, min_z=3.0, full_z=4.5) == pytest.approx(0.725)
    assert margin_score(9.0, min_z=3.0, full_z=4.5) == pytest.approx(0.85)          # capped
    assert margin_score(2.0, min_z=3.0, full_z=4.5) < 0.60                          # cut off
    assert margin_score(100.0) < 0.90                                               # never auto-confirmed


def test_margin_z_uses_the_query_top_window():
    sims = np.array([0.1] * 100 + [0.5, 0.5, 0.9])
    mean, std = margin_z(sims, window=3)
    assert mean == pytest.approx((0.5 + 0.5 + 0.9) / 3) and std > 0


def test_queries_get_the_bge_instruction_and_passages_do_not():
    seen = []

    def enc(texts):
        seen.extend(texts)
        return np.ones((len(texts), 4), dtype=np.float32)
    er = EmbeddingRetriever(enabled=True, encoder=enc)
    er.encode(["sugar problem"], query=True)
    er.encode(["Type 2 diabetes mellitus"])
    assert seen == [settings.ICD_EMBEDDING_QUERY_PREFIX + "sugar problem", "Type 2 diabetes mellitus"]
    assert settings.ICD_EMBEDDING_QUERY_PREFIX == "Represent this sentence for searching relevant passages: "


# ------------------------------------------------------------------ fake index helpers
class FakeEncoder:
    """Deterministic 4-d vectors keyed by text (query prefix ignored); unknown text -> a fixed direction."""
    def __init__(self, table):
        self.table = table

    def __call__(self, texts):
        out = []
        for t in texts:
            t = t.replace(settings.ICD_EMBEDDING_QUERY_PREFIX, "")
            v = np.array(self.table.get(t.lower(), [0, 0, 0, 1]), dtype=np.float32)
            out.append(v / np.linalg.norm(v))
        return np.vstack(out)


def _write_index(build_dir: Path, cat, codes, vectors, **meta_over):
    stem = Path(cat.db_path).stem
    vec = np.asarray(vectors, dtype=np.float32)
    vec /= np.linalg.norm(vec, axis=1, keepdims=True)
    np.save(build_dir / f"{stem}.emb.npy", vec.astype(np.float16))
    (build_dir / f"{stem}.emb.codes.json").write_text(json.dumps(codes), encoding="utf-8")
    meta = {"model": settings.ICD_EMBEDDING_MODEL, "dim": vec.shape[1], "file": f"{stem}.emb.npy",
            "codes_file": f"{stem}.emb.codes.json", "count": len(codes),
            "codes_sha256": hybrid.sha256_file(build_dir / f"{stem}.emb.codes.json"),
            "edition_db_sha256": hybrid.sha256_file(Path(cat.db_path)),
            "noise_floor": 0.5, "positive_median": 0.9}
    meta.update(meta_over)
    manifest = {"icd": [{"edition": cat.edition, "code_system": cat.code_system, "db": Path(cat.db_path).name,
                         "embeddings": meta}]}
    (build_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _fy(edition):
    return next(e for e in get_icd_catalog().editions if e.edition == edition)


# ------------------------------------------------------------------ status / fallback
def test_flag_off_reports_not_configured():
    er = EmbeddingRetriever(enabled=False)
    assert er.available() is False and "not configured" in er.status()


@store
def test_flag_on_without_index_reports_and_falls_back(tmp_path, monkeypatch):
    from src.coding.retriever import ICDRetriever
    cat = _fy("FY2026")                                         # no index is ever built for FY2026
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({}))
    assert er.available(cat) is False
    assert er.status(cat) == "index not built for ICD-10-CM FY2026; using lexical channels"
    off = ICDRetriever()._search(cat, "essential hypertension")
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", True)
    monkeypatch.setattr(hybrid, "_SHARED", er)
    on = ICDRetriever()._search(cat, "essential hypertension")   # must not raise
    assert on == off


@store
def test_index_for_other_model_or_changed_edition_is_refused(tmp_path):
    cat = _fy("FY2027")
    _write_index(tmp_path, cat, ["I10"], [[1, 0, 0, 0]], model="some/other-model")
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({}))
    assert not er.available(cat) and "another model" in er.status(cat)
    _write_index(tmp_path, cat, ["I10"], [[1, 0, 0, 0]], edition_db_sha256="0" * 64)
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({}))
    assert not er.available(cat) and "edition changed" in er.status(cat)


# ------------------------------------------------------------------ closed set
@store
def test_closed_set_only_billable_codes_of_the_loaded_edition(tmp_path):
    cat = _fy("FY2027")
    # index rows: a valid billable code, a code that is not in the edition, a non-billable header
    _write_index(tmp_path, cat, ["I10", "ZZ9.99", "E11"], [[1, 0, 0, 0], [0.99, 0.1, 0, 0], [0.98, 0.2, 0, 0]])
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({"high blood pressure": [1, 0, 0, 0]}))
    assert er.available(cat), er.status(cat)
    hits = er.search(cat, "high blood pressure", top_k=10)
    assert [c for c, _, _ in hits] == ["I10"]


@store
def test_fused_search_appends_embedding_codes_and_stays_closed(tmp_path, monkeypatch):
    from src.coding.retriever import ICDRetriever
    cat = _fy("FY2027")
    _write_index(tmp_path, cat, ["G35.D", "ZZ9.99"], [[1, 0, 0, 0], [1, 0.01, 0, 0]])
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({"zzq unknown words": [1, 0, 0, 0]}))
    off = ICDRetriever()._search(cat, "zzq unknown words")
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", True)
    monkeypatch.setattr(hybrid, "_SHARED", er)
    res = ICDRetriever()._search(cat, "zzq unknown words")
    codes = [r["code"] for r in res]
    assert codes[:len(off)] == [r["code"] for r in off]          # lexical part unchanged
    assert "G35.D" in codes and "ZZ9.99" not in codes             # closed set
    assert all(r["score"] <= 0.85 for r in res if r["match_type"] == "embedding")


@store
def test_embedding_cannot_displace_the_lexical_top1_k50_regression(tmp_path, monkeypatch):
    """Flag on once moved "Crohn's disease" from K50.90 to K50.914 ("with abscess", undocumented)."""
    from src.coding.retriever import ICDRetriever
    cat = _fy("FY2027")
    # K50.914 is found by BM25 AND embeddings, K50.90 only by BM25: RRF used to put K50.914 first
    _write_index(tmp_path, cat, ["K50.914", "G35.D"], [[1, 0, 0, 0], [0, 1, 0, 0]])
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path, encoder=FakeEncoder({"crohn's disease": [1, 0, 0, 0]}))
    off = ICDRetriever()._search(cat, "Crohn's disease")
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", True)
    monkeypatch.setattr(hybrid, "_SHARED", er)
    on = ICDRetriever()._search(cat, "Crohn's disease")
    assert off[0]["code"] == "K50.90" and on[0]["code"] == "K50.90"
    assert [r["code"] for r in on[:len(off)]] == [r["code"] for r in off]


# ------------------------------------------------------------------ store refactor keeps behaviour
@store
@pytest.mark.parametrize("q", ["essential hypertension", "pnuemonia", "type 2 diabetes mellitus", "htn", "gout",
                               "chronic kidney disease stage 3", "kidneys failing"])
def test_search_channels_reproduce_search_candidates(q):
    cat = _fy("FY2027")
    ch = cat.search_channels(q)
    assert set(ch) == {"exact", "bm25", "fuzzy"}
    assert cat.search_candidates(q, top_k=10) == cat.merge_channels(ch, top_k=10)


# ------------------------------------------------------------------ real model (local only)
def _model_cached() -> bool:
    return any(Path(settings.ICD_EMBEDDING_CACHE_DIR).glob("**/model_optimized.onnx"))


@pytest.mark.skipif(not _model_cached(), reason="embedding model not downloaded (run the icd-embeddings ingest)")
def test_real_model_ranks_a_paraphrase_close_to_its_code():
    er = EmbeddingRetriever(enabled=True)
    v = er.encode(["high blood pressure", "essential hypertension", "fracture of the femur"])
    assert v.shape == (3, settings.ICD_EMBEDDING_DIM)
    assert float(v[0] @ v[1]) > float(v[0] @ v[2])
