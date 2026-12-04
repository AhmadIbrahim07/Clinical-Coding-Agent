"""
Hybrid ICD retrieval components (C2).

Channels (all restricted to the loaded code set - rule 1):
  1. Exact: official titles, inclusion terms, Alphabetic Index entries, curated synonyms.
  2. Lexical: SQLite FTS5 BM25 over titles / inclusion terms / index entries, rescored.
  3. Character-level fuzzy (rapidfuzz token_sort_ratio) over titles and index phrases -
     recovers misspellings ("pnuemonia"); used only when channels 1-2 find no strong match.
  4. Dense embeddings (fastembed, BAAI/bge-small-en-v1.5, ONNX on CPU): behind
     ICD_EMBEDDINGS_ENABLED (default off). The index is built per edition at ingest time
     (`python -m src.terminology.ingest icd-embeddings`); see docs/adr/0001-icd-embedding-index.md.

When the embedding channel is on and available, the four rankings are combined with reciprocal
rank fusion (RRF) for ORDER only; scores and the 0.60 cut-off are explained in
docs/adr/0002-rrf-fusion-and-scores.md. When it is off or unavailable, retrieval is unchanged.
"""

import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from src.config import settings

log = logging.getLogger(__name__)

EXACT_PIN = 0.97                 # exact title / synonym / inclusion term / complete index entry
EMBEDDING_FLOOR_SCORE = 0.60     # = ICD_MIN_CANDIDATE_SCORE: what a cosine at the noise floor maps to
EMBEDDING_MAX_SCORE = 0.85       # below the 0.90 auto-"confirmed" level: embedding-only codes need review


def rrf_fuse(rankings: Iterable[Sequence[str]], k: int = 60) -> List[str]:
    """Reciprocal rank fusion: score(d) = sum over rankings of 1 / (k + rank)."""
    scores: Dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda x: (-scores[x], x))


def embedding_score(cos: float, noise_floor: float, positive_median: float) -> float:
    """Score for a code found ONLY by the embedding channel (ADR 0002).

    noise_floor -> 0.60 (the cut-off), positive_median and above -> 0.85 (cap). Below the noise
    floor the score falls under 0.60, so the unchanged cut-off drops the code."""
    if cos < noise_floor:
        return round(EMBEDDING_FLOOR_SCORE * max(cos, 0.0) / max(noise_floor, 1e-6), 3) if cos > 0 else 0.0
    span = max(positive_median - noise_floor, 1e-6)
    frac = min(1.0, (cos - noise_floor) / span)
    return round(EMBEDDING_FLOOR_SCORE + (EMBEDDING_MAX_SCORE - EMBEDDING_FLOOR_SCORE) * frac, 3)


def fuse(rankings: Sequence[Sequence[str]], lexical: Dict[str, Tuple[float, str]], embedding: Dict[str, float],
         noise_floor: float, positive_median: float, k: int = 60) -> List[Tuple[str, float, str]]:
    """(code, score, match_type) in fused order.

    Order: exact matches (lexical score >= 0.97, match type exact_*) first by score, then RRF over
    all rankings. Score: the best lexical score when the code was found lexically (an embedding hit
    never raises it); otherwise the embedding score mapping above."""
    order = rrf_fuse(rankings, k=k)
    pinned = sorted((c for c, (s, mt) in lexical.items() if s >= EXACT_PIN and mt.startswith("exact")),
                    key=lambda c: (-lexical[c][0], order.index(c) if c in order else 10 ** 6, c))
    rest = [c for c in order if c not in set(pinned)]
    out = []
    for c in pinned + rest:
        if c in lexical:
            out.append((c, lexical[c][0], lexical[c][1]))
        elif c in embedding:
            out.append((c, embedding_score(embedding[c], noise_floor, positive_median), "embedding"))
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_HASH_CACHE: Dict[Tuple[str, float, int], str] = {}


def _cached_sha(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_mtime, st.st_size)
    if key not in _HASH_CACHE:
        _HASH_CACHE[key] = sha256_file(path)
    return _HASH_CACHE[key]


class _Index:
    def __init__(self, codes: List[str], vectors: np.ndarray, noise_floor: float, positive_median: float):
        self.codes = codes
        self.vectors = vectors                      # float32, L2-normalised rows
        self.noise_floor = noise_floor
        self.positive_median = positive_median


class EmbeddingRetriever:
    """Dense retrieval over one edition's embedding index.

    Never raises: any problem (flag off, fastembed missing, model not downloaded, index missing or
    built for another edition/model) switches the channel off and status() says why."""

    def __init__(self, model_name: Optional[str] = None, build_dir: Optional[Path] = None,
                 encoder: Optional[Callable[[List[str]], np.ndarray]] = None, enabled: Optional[bool] = None):
        self.model_name = model_name or settings.ICD_EMBEDDING_MODEL
        self.build_dir = Path(build_dir or settings.BUILD_DIR)
        self._enabled = enabled
        self._encoder = encoder
        self._model = None
        self._model_error: Optional[str] = None
        self._indexes: Dict[str, object] = {}       # edition label -> _Index or reason string
        self._lock = threading.Lock()
        self._logged: set = set()

    # ------------------------------------------------------------ status
    @property
    def enabled(self) -> bool:
        return settings.ICD_EMBEDDINGS_ENABLED if self._enabled is None else self._enabled

    def _installed(self) -> bool:
        if self._encoder is not None:
            return True
        try:
            import fastembed  # noqa: F401
            return True
        except Exception:
            return False

    def status(self, cat=None) -> str:
        if not self.enabled:
            return "embedding channel not configured: ICD_EMBEDDINGS_ENABLED is false"
        if not self._installed():
            return "fastembed not installed; embedding channel disabled"
        if cat is None:
            return "enabled; availability is decided per ICD edition"
        idx = self._index(cat)
        if isinstance(idx, str):
            return idx
        if self._encoder is None and self._load_model() is None:
            return self._model_error or "embedding model could not be loaded; using lexical channels"
        return f"available for {cat.label} ({len(idx.codes)} codes, {self.model_name})"

    def available(self, cat=None) -> bool:
        if cat is None or not self.enabled or not self._installed():
            return False
        return self.status(cat).startswith("available")

    def _note(self, msg: str):
        if msg not in self._logged:          # once per process; never includes document text (no PHI)
            self._logged.add(msg)
            log.info("icd embeddings: %s", msg)

    # ------------------------------------------------------------ loading
    def _manifest_entry(self, cat) -> Optional[dict]:
        p = self.build_dir / "manifest.json"
        if not p.exists():
            return None
        for e in json.loads(p.read_text(encoding="utf-8")).get("icd", []):
            if e.get("edition") == cat.edition and e.get("code_system") == cat.code_system:
                return e
        return None

    def _index(self, cat):
        label = cat.label
        with self._lock:
            if label in self._indexes:
                return self._indexes[label]
            result = self._load_index(cat)
            self._indexes[label] = result
        if isinstance(result, str):
            self._note(result)
        return result

    def _load_index(self, cat):
        not_built = f"index not built for {cat.label}; using lexical channels"
        db_path = getattr(cat, "db_path", None)
        entry = self._manifest_entry(cat) if db_path else None
        meta = (entry or {}).get("embeddings")
        if not meta:
            return not_built
        vec_path, codes_path = self.build_dir / meta["file"], self.build_dir / meta["codes_file"]
        if not (vec_path.exists() and codes_path.exists()):
            return not_built
        if meta.get("model") != self.model_name or int(meta.get("dim", -1)) <= 0:
            return f"index for {cat.label} was built with another model ({meta.get('model')}); using lexical channels"
        try:
            if _cached_sha(Path(db_path)) != meta.get("edition_db_sha256"):
                return f"edition changed since the index for {cat.label} was built; rebuild it; using lexical channels"
            if _cached_sha(codes_path) != meta.get("codes_sha256"):
                return f"index files for {cat.label} do not match the manifest; rebuild it; using lexical channels"
            codes = json.loads(codes_path.read_text(encoding="utf-8"))
            vectors = np.load(vec_path).astype(np.float32)
        except Exception as exc:  # corrupt or unreadable files: never crash retrieval
            return f"index for {cat.label} could not be read ({type(exc).__name__}); using lexical channels"
        if vectors.shape != (len(codes), int(meta["dim"])):
            return f"index for {cat.label} has the wrong shape; rebuild it; using lexical channels"
        return _Index(codes, vectors, float(meta["noise_floor"]), float(meta["positive_median"]))

    def _load_model(self):
        if self._model is not None or self._model_error is not None:
            return self._model
        try:
            from fastembed import TextEmbedding
            self._model = TextEmbedding(self.model_name, cache_dir=str(settings.ICD_EMBEDDING_CACHE_DIR),
                                        local_files_only=True)      # never downloads at query time
        except Exception as exc:
            self._model_error = (f"embedding model {self.model_name} not downloaded or not loadable "
                                 f"({type(exc).__name__}); run the icd-embeddings ingest; using lexical channels")
            self._note(self._model_error)
        return self._model

    # ------------------------------------------------------------ encoding / search
    def encode(self, texts: List[str]) -> np.ndarray:
        if self._encoder is not None:
            v = np.asarray(self._encoder(texts), dtype=np.float32)
        else:
            model = self._load_model()
            if model is None:
                raise RuntimeError(self._model_error)
            v = np.vstack(list(model.embed(texts))).astype(np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)

    def thresholds(self, cat) -> Tuple[float, float]:
        idx = self._index(cat)
        return (idx.noise_floor, idx.positive_median) if not isinstance(idx, str) else (1.0, 1.0)

    def search(self, cat, text: str, top_k: int = 20) -> List[Tuple[str, float]]:
        """[(code, cosine)] best first. Closed set: only billable codes of `cat` are returned."""
        if not self.available(cat):
            return []
        idx = self._index(cat)
        try:
            q = self.encode([text])[0]
        except Exception as exc:
            self._note(f"query encoding failed ({type(exc).__name__}); using lexical channels")
            return []
        sims = idx.vectors @ q
        n = min(len(sims), top_k * 3)
        top = np.argpartition(-sims, n - 1)[:n] if n < len(sims) else np.arange(len(sims))
        out = []
        for i in sorted(top, key=lambda j: -sims[j]):
            code = idx.codes[i]
            if _billable_in(cat, code):
                out.append((code, float(sims[i])))
            if len(out) >= top_k:
                break
        return out


def _billable_in(cat, code: str) -> bool:
    row = cat._row(code) if hasattr(cat, "_row") else None
    if row is not None:
        return bool(row["billable"])
    entry = cat.get_code(code) if not hasattr(cat, "_row") else None
    return bool(entry and entry.get("billable"))


_SHARED: Optional[EmbeddingRetriever] = None
_SHARED_LOCK = threading.Lock()


def get_embedding_retriever() -> EmbeddingRetriever:
    """Process-wide instance, so the model and each index load once."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = EmbeddingRetriever()
        return _SHARED
