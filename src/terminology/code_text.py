"""
Text that describes one ICD code: title + inclusion terms ("inclusion" and "includes" notes on the
code itself) + Alphabetic Index terms that point at the code. Shared by the embedding index build
(src/terminology/ingest/icd_embeddings.py) and the cross-encoder reranker (src/coding/cross_encoder.py),
so both see the same description of a code.
"""
from typing import Iterable

MAX_TEXT_CHARS = 600             # p95 of these texts is ~320 chars; caps the rare very long ones
MAX_INDEX_TERMS = 15


def compose(title: str, inclusions: Iterable[str], index_terms: Iterable[str], max_chars: int = MAX_TEXT_CHARS) -> str:
    parts, seen = [title], {title.lower()}
    terms = [t.replace(" > ", " ") for t in index_terms][:MAX_INDEX_TERMS]
    for t in list(inclusions) + terms:
        if t.lower() not in seen:
            seen.add(t.lower())
            parts.append(t)
    return "; ".join(parts)[:max_chars]


def for_code(conn, code: str, max_chars: int = MAX_TEXT_CHARS) -> str:
    """Enriched text for one code from an edition store connection (sqlite3, read-only)."""
    row = conn.execute("SELECT title FROM codes WHERE code = ?", (code,)).fetchone()
    if row is None:
        return ""
    incl = [r[0] for r in conn.execute("SELECT text FROM notes WHERE scope = ? AND kind IN ('inclusion', 'includes')",
                                       (code,))]
    terms = [r[0] for r in conn.execute("SELECT term FROM index_terms WHERE code = ? ORDER BY id", (code,))]
    return compose(row[0], incl, terms, max_chars)
