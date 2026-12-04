"""
Embedding index for an ICD edition (docs/adr/0001-icd-embedding-index.md).

    python -m src.terminology.ingest icd-embeddings                 # FY2027 (settings.ICD_EMBEDDING_EDITIONS)
    python -m src.terminology.ingest icd-embeddings --edition all   # every ICD-10-CM edition in the manifest

For every billable code: text = title + inclusion terms ("inclusion" and "includes" notes on the
code itself) + Alphabetic Index terms that point at the code. The model (fastembed,
BAAI/bge-small-en-v1.5, CPU) is downloaded into ICD_EMBEDDING_CACHE_DIR on first use; this is the only
step that may download it - retrieval loads it with local_files_only.

Outputs next to the edition's SQLite store: <stem>.emb.npy (float16, L2-normalised) and
<stem>.emb.codes.json, written atomically; the manifest entry of the edition gets "embeddings".
The two score thresholds (ADR 0002) are computed here from the terminology alone.
"""
import json
import os
import time
from pathlib import Path
from typing import Dict, List

import numpy as np

from src.coding.hybrid import sha256_file
from src.config import settings
from src.terminology.ingest.common import now_iso

MAX_TEXT_CHARS = 600             # p95 of the texts is ~320 chars; caps the rare very long ones
MAX_INDEX_TERMS = 15
# Strings that are not diagnoses: their best match is noise (ADR 0002 noise_floor).
NOISE_STRINGS = [
    "Diagnosis:", "Rx:", "Plan", "Follow up in 2 weeks", "Review after one month", "Allergies: NKDA", "Date: 2026-11-02",
    "Age: 45 years", "Sex: Female", "Tab Amlodipine 5 mg OD x 30 days", "Cap Omeprazole 20 mg OD x 14 days",
    "Tab Paracetamol 500 mg TDS x 5 days", "Tab Metformin 500 mg BD", "Inj Ceftriaxone 1 g IV BD", "Syrup Cough 10 ml TDS",
    "Advice: drink plenty of fluids", "Investigations: CBC, LFT, RFT", "BP 120/80 mmHg", "Pulse 78/min", "Temp 98.6 F",
    "Weight 70 kg", "Height 170 cm", "Signature", "Clinic stamp", "Next visit", "Continue same", "Stop after 5 days",
    "Before meals", "After food", "At bedtime", "Morning and evening", "Take with water", "Do not drive",
    "Blue", "Table", "Window", "Running", "Quickly", "Seventeen", "Paper", "Telephone number", "Address line",
    "Page 2 of 3", "Reference number", "Invoice", "Thank you", "Hello", "Monday", "Tuesday morning", "Yes",
]
POSITIVE_SAMPLE = 1000


def _texts(conn) -> (List[str], List[str]):
    codes, titles = [], {}
    for code, title in conn.execute("SELECT code, title FROM codes WHERE billable = 1 ORDER BY code"):
        codes.append(code)
        titles[code] = title
    incl: Dict[str, List[str]] = {}
    for scope, text in conn.execute("SELECT scope, text FROM notes WHERE kind IN ('inclusion', 'includes')"):
        incl.setdefault(scope, []).append(text)
    terms: Dict[str, List[str]] = {}
    for code, term in conn.execute("SELECT code, term FROM index_terms ORDER BY id"):
        terms.setdefault(code, []).append(term.replace(" > ", " "))
    texts = []
    for c in codes:
        parts, seen = [titles[c]], {titles[c].lower()}
        for t in incl.get(c, []) + terms.get(c, [])[:MAX_INDEX_TERMS]:
            if t.lower() not in seen:
                seen.add(t.lower())
                parts.append(t)
        texts.append("; ".join(parts)[:MAX_TEXT_CHARS])
    return codes, texts


def _model_file_sha(cache_dir: Path) -> str:
    files = sorted(cache_dir.glob("**/model_optimized.onnx"))
    return sha256_file(files[0]) if files else ""


def build(entry: Dict, build_dir: Path, model_name: str = None, batch_size: int = 32) -> Dict:
    import sqlite3
    import fastembed
    from fastembed import TextEmbedding

    model_name = model_name or settings.ICD_EMBEDDING_MODEL
    cache_dir = Path(settings.ICD_EMBEDDING_CACHE_DIR)
    cache_dir.mkdir(parents=True, exist_ok=True)
    db = build_dir / entry["db"]
    stem = db.stem
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    codes, texts = _texts(conn)
    model = TextEmbedding(model_name, cache_dir=str(cache_dir))     # downloads once into the cache

    # Small batches of similar length: padding to the longest text in a batch dominates CPU time
    # (batch 256 unsorted ran at < 4 texts/s on a T460s; sorted batches of 32 run at ~35/s).
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    t0 = time.perf_counter()
    vec = np.zeros((len(texts), settings.ICD_EMBEDDING_DIM), dtype=np.float32)
    for n, (i, v) in enumerate(zip(order, model.embed([texts[i] for i in order], batch_size=batch_size)), 1):
        vec[i] = v
        if n % 5000 == 0:
            rate = n / (time.perf_counter() - t0)
            print(f"  {entry['edition']}: {n}/{len(texts)} ({rate:.0f}/s, ~{(len(texts) - n) / rate / 60:.1f} min left)",
                  flush=True)
    vec /= np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-12)
    if not np.all(np.linalg.norm(vec, axis=1) > 0.99):
        raise RuntimeError("some codes were not embedded (zero vectors); index not written")

    def enc(strings):
        e = np.vstack(list(model.embed(strings))).astype(np.float32)
        return e / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-12)

    # ADR 0002 thresholds, from the terminology alone (never from the evaluation set)
    noise_top1 = (enc(NOISE_STRINGS) @ vec.T).max(axis=1)
    noise_floor = float(np.percentile(noise_top1, 99))
    pos_terms, pos_rows = [], []
    row_of = {c: i for i, c in enumerate(codes)}
    sample = conn.execute("SELECT code, term FROM index_terms WHERE id % 37 = 0 ORDER BY id").fetchall()
    for code, term in sample:
        if code in row_of:
            pos_terms.append(term.replace(" > ", " "))
            pos_rows.append(row_of[code])
        if len(pos_terms) >= POSITIVE_SAMPLE:
            break
    pos_cos = (enc(pos_terms) * vec[pos_rows]).sum(axis=1)
    positive_median = float(np.median(pos_cos))
    conn.close()

    vec_name, codes_name = f"{stem}.emb.npy", f"{stem}.emb.codes.json"
    tmp_vec, tmp_codes = build_dir / (vec_name + ".tmp.npy"), build_dir / (codes_name + ".tmp")
    np.save(tmp_vec, vec.astype(np.float16))
    tmp_codes.write_text(json.dumps(codes), encoding="utf-8")
    os.replace(tmp_vec, build_dir / vec_name)
    os.replace(tmp_codes, build_dir / codes_name)
    return {
        "model": model_name,
        "model_source": "huggingface:Qdrant/bge-small-en-v1.5-onnx-Q (fastembed)",
        "model_file_sha256": _model_file_sha(cache_dir),
        "fastembed_version": fastembed.__version__,
        "dim": int(vec.shape[1]),
        "built_at": now_iso(),
        "count": len(codes),
        "file": vec_name,
        "codes_file": codes_name,
        "codes_sha256": sha256_file(build_dir / codes_name),
        "edition_db_sha256": sha256_file(db),
        "text_recipe": "title; inclusion + includes notes on the code; up to 15 Alphabetic Index terms",
        "noise_floor": round(noise_floor, 4),
        "positive_median": round(positive_median, 4),
        "threshold_sources": {"noise_floor": f"99th percentile top-1 cosine of {len(NOISE_STRINGS)} non-diagnosis strings",
                              "positive_median": f"median cosine of {len(pos_terms)} Alphabetic Index terms to their own code"},
        "seconds": round(time.perf_counter() - t0, 1),
    }
