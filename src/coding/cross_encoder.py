"""
Cross-encoder reranker for ICD candidates (docs/adr/0003-reranker.md).

Behind ICD_RERANKER_ENABLED (default off). fastembed TextCrossEncoder on CPU; the model is loaded
with local_files_only (download it with `python -m src.terminology.ingest reranker-models`).

The reranker scores (diagnosis mention, code description) pairs for a pooled candidate list
(lexical top-N plus embedding top-N) and reorders it under fixed safety rules:
  1. exact matches (score >= 0.97, match type exact_*) stay pinned first;
  2. otherwise a strong lexical top-1 (score >= ICD_RERANKER_PIN_LEXICAL, 0.90) keeps rank 1;
  3. everything else is ordered by the rerank score.
Lexical codes keep their lexical score (and the unchanged 0.60 cut-off). Codes that only the
embedding channel found are scored from the calibrated rerank score s (sigmoid of the logit):
  score = 0.60 + 0.25 * clamp((s - T) / (1 - T)),  T = ICD_RERANKER_MIN_SCORE (chosen on dev),
so below T they fall under the cut-off, and they never exceed 0.85 (always needs review).
The rerank score is returned per candidate ("rerank") and stored as a confidence feature.

Never raises: flag off, fastembed missing, model not downloaded or not loadable -> the candidate
list is returned unchanged and status() says why.
"""
import json
import logging
import math
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Dict, List, Optional

from src.config import settings

log = logging.getLogger(__name__)

EXACT_PIN = 0.97
FLOOR_SCORE = 0.60
MAX_SCORE = 0.85


def sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0 else math.exp(x) / (1.0 + math.exp(x))


def reranked_score(s: float, min_score: Optional[float] = None) -> float:
    """Score of an embedding-only code from its calibrated rerank score s (0..1)."""
    t = settings.ICD_RERANKER_MIN_SCORE if min_score is None else min_score
    if s < t:
        return round(FLOOR_SCORE * max(s, 0.0) / max(t, 1e-9), 4)
    frac = min(1.0, (s - t) / max(1.0 - t, 1e-9))
    return round(FLOOR_SCORE + (MAX_SCORE - FLOOR_SCORE) * frac, 4)


def rerank_order(pool: List[Dict], scores: Dict[str, float], min_score: Optional[float] = None,
                 pin_lexical: Optional[float] = None) -> List[Dict]:
    """Reorder `pool` (lexical candidates first, best lexical first; then embedding-only) by
    `scores` (code -> calibrated rerank score) under the safety rules above. Returns copies."""
    pin_lexical = settings.ICD_RERANKER_PIN_LEXICAL if pin_lexical is None else pin_lexical
    items = [dict(c, rerank=scores.get(c["code"])) for c in pool]
    pinned = [c for c in items if c["match_type"] != "embedding" and c["score"] >= EXACT_PIN
              and c["match_type"].startswith("exact")]
    if not pinned and items and items[0]["match_type"] != "embedding" and items[0]["score"] >= pin_lexical:
        pinned = [items[0]]
    ids = {id(c) for c in pinned}
    rest = [c for c in items if id(c) not in ids]
    order = {id(c): i for i, c in enumerate(items)}
    rest.sort(key=lambda c: (-(c["rerank"] if c["rerank"] is not None else -1.0), order[id(c)]))
    for c in rest:
        if c["match_type"] == "embedding" and c["rerank"] is not None:
            c["score"] = reranked_score(c["rerank"], min_score)
    return pinned + rest


def code_document(cat, code: str, mode: Optional[str] = None) -> str:
    """The text the cross-encoder reads for a code: enriched (title + inclusion + index terms, the
    embedding-index recipe) or title only."""
    mode = mode or settings.ICD_RERANKER_DOC_TEXT
    row = cat._row(code) if hasattr(cat, "_row") else None
    title = row["title"] if row is not None else ((cat.get_code(code) or {}).get("title") or code)
    if mode == "title" or not hasattr(cat, "_conn"):
        return title
    from src.terminology.code_text import for_code
    return for_code(cat._conn(), row["code"] if row is not None else code) or title


class CrossEncoderReranker:
    def __init__(self, model_name: Optional[str] = None, enabled: Optional[bool] = None,
                 scorer: Optional[Callable[[str, List[str]], List[float]]] = None,
                 doc_text: Optional[Callable] = None):
        self.model_name = model_name or settings.ICD_RERANKER_MODEL
        self._enabled = enabled
        self._scorer = scorer                    # test hook: (query, docs) -> logits
        self._doc_text = doc_text or (lambda cat, code: code_document(cat, code))
        self._model = None
        self._model_error: Optional[str] = None
        self._lock = threading.Lock()
        self._docs: "OrderedDict[tuple, str]" = OrderedDict()
        self._mem: "OrderedDict[tuple, float]" = OrderedDict()     # in-process only (bounded)
        self.cache_path: Optional[Path] = None
        self._disk: Dict[str, float] = {}
        p = settings.ICD_RERANKER_CACHE_PATH
        if p and settings.ENVIRONMENT != "production":         # never write document text to disk in production
            self.cache_path = Path(p)
            if self.cache_path.exists():
                try:
                    self._disk = json.loads(self.cache_path.read_text(encoding="utf-8"))
                except Exception:
                    self._disk = {}

    # ------------------------------------------------------------ status
    @property
    def enabled(self) -> bool:
        return settings.ICD_RERANKER_ENABLED if self._enabled is None else self._enabled

    def status(self) -> str:
        if not self.enabled:
            return "reranker not configured: ICD_RERANKER_ENABLED is false"
        if self._scorer is not None:
            return f"available ({self.model_name}, test scorer)"
        try:
            import fastembed  # noqa: F401
        except Exception:
            return "fastembed not installed; reranker disabled"
        if self._load() is None:
            return self._model_error
        return f"available ({self.model_name})"

    def available(self) -> bool:
        return self.enabled and self.status().startswith("available")

    def _load(self):
        if self._model is not None or self._model_error is not None:
            return self._model
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            self._model = TextCrossEncoder(self.model_name, cache_dir=str(settings.ICD_EMBEDDING_CACHE_DIR),
                                           local_files_only=True)
        except Exception as exc:
            self._model_error = (f"reranker model {self.model_name} not downloaded or not loadable "
                                 f"({type(exc).__name__}); run `python -m src.terminology.ingest reranker-models`; "
                                 "candidates are not reranked")
            log.info("icd reranker: %s", self._model_error)       # no document text (no PHI)
        return self._model

    # ------------------------------------------------------------ scoring
    def score(self, query: str, docs: List[str]) -> List[float]:
        """Calibrated scores (sigmoid of the logits), cached per (model, query, doc)."""
        out: List[Optional[float]] = [None] * len(docs)
        todo = []
        for i, d in enumerate(docs):
            key = (self.model_name, query, d)
            if key in self._mem:
                out[i] = self._mem[key]
            elif self.cache_path is not None and json.dumps(key) in self._disk:
                out[i] = self._disk[json.dumps(key)]
            else:
                todo.append(i)
        if todo:
            batch = [docs[i] for i in todo]
            if self._scorer is not None:
                logits = list(self._scorer(query, batch))
            else:
                model = self._load()
                if model is None:
                    raise RuntimeError(self._model_error)
                logits = list(model.rerank(query, batch, batch_size=32))
            for i, lg in zip(todo, logits):
                s = sigmoid(float(lg))
                out[i] = s
                key = (self.model_name, query, docs[i])
                self._mem[key] = s
                if self.cache_path is not None:
                    self._disk[json.dumps(key)] = s
            while len(self._mem) > 20000:
                self._mem.popitem(last=False)
        return out

    def _document(self, cat, code: str) -> str:
        key = (getattr(cat, "label", ""), code, settings.ICD_RERANKER_DOC_TEXT)
        if key not in self._docs:
            self._docs[key] = self._doc_text(cat, code)
            while len(self._docs) > 50000:
                self._docs.popitem(last=False)
        return self._docs[key]

    def rerank(self, cat, query: str, pool: List[Dict]) -> List[Dict]:
        """The pool reordered and rescored (see module docstring); unchanged if unavailable."""
        if not pool or not self.available():
            return pool
        try:
            docs = [self._document(cat, c["code"]) for c in pool]
            scores = dict(zip([c["code"] for c in pool], self.score(query, docs)))
        except Exception as exc:
            log.info("icd reranker: scoring failed (%s); candidates are not reranked", type(exc).__name__)
            return pool
        return rerank_order(pool, scores)

    def save_cache(self):
        if self.cache_path is not None and self._disk:
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._disk), encoding="utf-8")
            tmp.replace(self.cache_path)


_SHARED: Optional[CrossEncoderReranker] = None
_SHARED_LOCK = threading.Lock()


def get_cross_encoder() -> CrossEncoderReranker:
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = CrossEncoderReranker()
            if _SHARED.cache_path is not None:
                import atexit
                atexit.register(_SHARED.save_cache)
        return _SHARED
