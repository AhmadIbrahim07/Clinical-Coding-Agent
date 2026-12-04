"""
Embedding retrieval channel (docs/adr/0001-icd-embedding-index.md, 0002-rrf-fusion-and-scores.md).

- Fusion order (RRF, exact matches pinned) on hand-built rankings.
- Flag on but index missing / built for another edition or model -> honest status, lexical fallback
  with results identical to flag off, never an exception.
- Closed set: the channel only returns codes that exist (billable) in the loaded edition.
- Embedding-only scores: below the noise floor -> under the 0.60 cut-off; capped at 0.85 (never
  auto-confirmed).
- A real-model test, skipped unless the model is already in the local cache (always skipped in CI).
"""
import json
from pathlib import Path

import numpy as np
import pytest

from src.coding import hybrid
from src.coding.hybrid import EmbeddingRetriever, embedding_score, fuse, rrf_fuse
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


def test_fuse_pins_exact_matches_and_keeps_lexical_scores():
    lexical = {"I10": (1.0, "exact_title"), "I11.9": (0.70, "fts_title"), "I15.9": (0.65, "fts_index")}
    rankings = [["I10", "I11.9", "I15.9"], ["I15.9", "I11.9"], ["R03.0", "I15.9", "I11.9"]]   # last = embedding
    out = fuse(rankings, lexical, embedding={"R03.0": 0.95, "I15.9": 0.9}, noise_floor=0.7, positive_median=0.9)
    codes = [c for c, _, _ in out]
    assert codes[0] == "I10"                                   # exact match stays on top
    assert codes.index("I15.9") < codes.index("I11.9")         # fused order, not lexical score order
    scores = {c: (s, mt) for c, s, mt in out}
    assert scores["I15.9"] == (0.65, "fts_index")              # an embedding hit never raises a lexical score
    assert scores["R03.0"][1] == "embedding" and scores["R03.0"][0] == pytest.approx(0.85)


def test_embedding_only_score_mapping():
    assert embedding_score(0.95, noise_floor=0.7, positive_median=0.9) == pytest.approx(0.85)   # capped
    assert embedding_score(0.80, noise_floor=0.7, positive_median=0.9) == pytest.approx(0.725)
    assert embedding_score(0.70, noise_floor=0.7, positive_median=0.9) == pytest.approx(0.60)
    assert embedding_score(0.60, noise_floor=0.7, positive_median=0.9) < 0.60                   # cut off
    assert embedding_score(1.00, noise_floor=0.7, positive_median=0.9) < 0.90                   # never auto-confirmed


# ------------------------------------------------------------------ fake index helpers
class FakeEncoder:
    """Deterministic 4-d vectors keyed by text; unknown text -> a fixed direction."""
    def __init__(self, table):
        self.table = table

    def __call__(self, texts):
        out = []
        for t in texts:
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
    assert [c for c, _ in hits] == ["I10"]


@store
def test_fused_search_uses_the_embedding_channel_and_stays_closed(tmp_path, monkeypatch):
    from src.coding.retriever import ICDRetriever
    cat = _fy("FY2027")
    _write_index(tmp_path, cat, ["I10", "ZZ9.99"], [[1, 0, 0, 0], [1, 0.01, 0, 0]])
    er = EmbeddingRetriever(enabled=True, build_dir=tmp_path,
                            encoder=FakeEncoder({"high blood pressure": [1, 0, 0, 0]}))
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", True)
    monkeypatch.setattr(hybrid, "_SHARED", er)
    res = ICDRetriever()._search(cat, "high blood pressure")
    codes = [r["code"] for r in res]
    assert "ZZ9.99" not in codes and "I10" in codes
    i10 = next(r for r in res if r["code"] == "I10")
    assert i10["score"] <= 0.85 or not i10["match_type"] == "embedding"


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
