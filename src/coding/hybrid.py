"""
Hybrid ICD retrieval components (C2).

Channels (all restricted to the loaded code set - rule 1):
  1. Exact: official titles, inclusion terms, Alphabetic Index entries, curated synonyms.
  2. Lexical: SQLite FTS5 BM25 over titles / inclusion terms / index entries, rescored.
  3. Character-level fuzzy (rapidfuzz token_sort_ratio) over titles and index phrases -
     recovers misspellings ("pnuemonia"); used only when channels 1-2 find no strong match.
  4. Dense embeddings (SapBERT / BGE): pluggable, NOT installed by default (needs torch and a
     model download). EmbeddingRetriever reports its status instead of pretending.
Rankings are combined with reciprocal rank fusion (RRF) for ordering ties.
"""

from typing import Dict, Iterable, List, Sequence


def rrf_fuse(rankings: Iterable[Sequence[str]], k: int = 60) -> List[str]:
    """Reciprocal rank fusion: score(d) = sum over rankings of 1 / (k + rank)."""
    scores: Dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda x: (-scores[x], x))


class EmbeddingRetriever:
    """Placeholder for a biomedical embedding retriever (SapBERT/BGE)."""

    def __init__(self, model_name: str = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"):
        self.model_name = model_name
        try:
            import sentence_transformers  # noqa: F401
            self._installed = True
        except Exception:
            self._installed = False

    def available(self) -> bool:
        return False  # never enabled implicitly: requires an approved model download + index build

    def status(self) -> str:
        if not self._installed:
            return "sentence-transformers not installed (requires torch); embedding channel disabled"
        return f"model {self.model_name} not configured / index not built; embedding channel disabled"
