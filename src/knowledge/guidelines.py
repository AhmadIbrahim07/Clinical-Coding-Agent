"""
Retrieval over the ICD-10-CM Official Coding Guidelines (docs/adr/0005-guideline-rag.md).

    GuidelineRetriever().search("hypertension with chronic kidney disease", k=3)
    -> [{"section_id": "I.C.9.a.2", "heading": ..., "page": ..., "text": ..., "score": ...}, ...]

BM25 (SQLite FTS5) top-20 and embedding top-20 (bge-small, the ICD model) fused with rrf_fuse.
Never raises: store missing -> available() False and [] everywhere; index or model missing ->
BM25 only. Retrieved text is display/explanation material only; it never changes a code.
"""
import json
import re
import sqlite3
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

import numpy as np

from src.config import settings

_UNSET = object()
POOL = 20
RRF_K = 60
_STOP = {"a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is", "it", "of", "on", "or",
         "the", "to", "with", "when", "code", "codes"}


def _manifest_entry(build_dir: Path) -> Optional[Dict]:
    p = Path(build_dir) / "manifest.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("ocg") if p.exists() else None
    except Exception:
        return None


class GuidelineRetriever:
    def __init__(self, entry=_UNSET, build_dir: Optional[Path] = None,
                 encoder: Optional[Callable[[List[str]], np.ndarray]] = None):
        self.build_dir = Path(build_dir or settings.BUILD_DIR)
        self.entry = _manifest_entry(self.build_dir) if entry is _UNSET else entry
        self._encoder = encoder
        self._lock = threading.Lock()
        self._conn = None
        self._status = None
        self._index = None          # (ids, vectors) | None
        self._index_reason = None
        self._load()

    # ------------------------------------------------------------ loading / status
    def _load(self):
        if not self.entry:
            self._status = "OCG store not built; run `python -m src.terminology.ingest ocg`"
            return
        db = self.build_dir / self.entry.get("db", "")
        if not db.is_file():
            self._status = f"OCG store not built ({db.name} missing); run `python -m src.terminology.ingest ocg`"
            return
        try:
            self._conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        except Exception as exc:
            self._status = f"OCG store unreadable ({type(exc).__name__})"
            return
        self._status = f"OCG {self.entry.get('edition')} ({self.entry.get('count')} sections)"
        meta = self.entry.get("embeddings")
        if not meta:
            self._index_reason = "no embedding index; BM25 only"
            return
        try:
            from src.coding.hybrid import sha256_file
            ids_path, vec_path = self.build_dir / meta["ids_file"], self.build_dir / meta["file"]
            if sha256_file(ids_path) != meta.get("ids_sha256"):
                self._index_reason = "index files do not match the manifest; BM25 only"
                return
            ids = json.loads(ids_path.read_text(encoding="utf-8"))
            vec = np.load(vec_path).astype(np.float32)
            if vec.shape[0] != len(ids):
                self._index_reason = "index has the wrong shape; BM25 only"
                return
            if self._encoder is None and meta.get("model") not in (None, settings.ICD_EMBEDDING_MODEL):
                self._index_reason = f"index built with {meta.get('model')}; BM25 only"
                return
            self._index = (ids, vec)
        except Exception as exc:
            self._index_reason = f"index unreadable ({type(exc).__name__}); BM25 only"

    def available(self) -> bool:
        return self._conn is not None

    def status(self) -> str:
        if not self.available():
            return self._status
        return f"{self._status}; {self.mode()}" + (f" ({self._index_reason})" if self._index_reason else "")

    def mode(self) -> str:
        if not self.available():
            return "unavailable"
        return "fused" if self._index is not None else "bm25"

    # ------------------------------------------------------------ channels
    def _encode(self, text: str) -> Optional[np.ndarray]:
        try:
            if self._encoder is not None:
                v = np.asarray(self._encoder([text]), dtype=np.float32)[0]
            else:
                from src.coding.hybrid import get_embedding_retriever
                v = get_embedding_retriever().encode([text], query=True)[0]
            return v / max(float(np.linalg.norm(v)), 1e-12)
        except Exception as exc:
            self._index_reason = f"query encoding failed ({type(exc).__name__}); BM25 only"
            return None

    def _bm25(self, query: str, n: int = POOL) -> List[str]:
        toks = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if t not in _STOP]
        if not toks:
            return []
        match = " OR ".join(f'"{t}"' for t in dict.fromkeys(toks))      # quoted: never FTS syntax
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT section_id FROM sections_fts WHERE sections_fts MATCH ? ORDER BY bm25(sections_fts) LIMIT ?",
                    (match, n)).fetchall()
            return [r[0] for r in rows]
        except Exception:
            return []

    def _dense(self, query: str, n: int = POOL) -> List[str]:
        if self._index is None:
            return []
        q = self._encode(query)
        if q is None:
            return []
        ids, vec = self._index
        sims = vec @ q
        return [ids[i] for i in np.argsort(-sims)[:n]]

    # ------------------------------------------------------------ public
    def search(self, query: str, k: int = 3, mode: Optional[str] = None) -> List[Dict]:
        """Top-k sections. mode: "bm25" | "embedding" | "fused" (default: fused when the index is
        usable, else BM25)."""
        if not self.available() or not (query or "").strip():
            return []
        mode = mode or self.mode()
        try:
            from src.coding.hybrid import rrf_fuse
            lists = []
            if mode in ("bm25", "fused"):
                lists.append(self._bm25(query))
            if mode in ("embedding", "fused"):
                lists.append(self._dense(query))
            lists = [l for l in lists if l]
            if not lists:
                return []
            score = {}
            for l in lists:
                for rank, sid in enumerate(l, 1):
                    score[sid] = score.get(sid, 0.0) + 1.0 / (RRF_K + rank)
            ranked = rrf_fuse(lists, k=RRF_K) if len(lists) > 1 else lists[0]
            out = []
            for sid in ranked[:k]:
                row = self.section(sid, exact=True)
                if row:
                    out.append(dict(row, score=round(score[sid], 5)))
            return out
        except Exception:
            return []

    def section(self, section_id: str, exact: bool = False) -> Optional[Dict]:
        """One section by id; without exact, falls back to the nearest existing ancestor."""
        if not self.available() or not section_id:
            return None
        sid = section_id.strip()
        while sid:
            try:
                with self._lock:
                    r = self._conn.execute("SELECT section_id, heading, path, text, page, edition FROM sections "
                                           "WHERE section_id = ?", (sid,)).fetchone()
            except Exception:
                return None
            if r:
                return dict(r)
            if exact or "." not in sid:
                return None
            sid = sid.rsplit(".", 1)[0]
        return None

    def section_ids(self) -> List[str]:
        if not self.available():
            return []
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT section_id FROM sections")]


_SHARED: Optional[GuidelineRetriever] = None
_SHARED_LOCK = threading.Lock()


def get_guideline_retriever() -> GuidelineRetriever:
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = GuidelineRetriever()
        return _SHARED
