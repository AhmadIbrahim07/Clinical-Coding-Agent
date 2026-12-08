"""
ICD-10-CM Official Guidelines for Coding and Reporting (OCG) -> section store + embedding index
(docs/adr/0005-guideline-rag.md).

    python -m src.terminology.ingest ocg        # FY2027: data/raw/guidelines/icd10cm-guidelines-fy2027.pdf

The PDF is parsed with pdfplumber, line by line, keeping each line's indentation (x0, x1) and whether
its title is set in bold. Section ids come from the outline hierarchy

    Section I.  ->  A.  ->  1.  ->  a.  ->  1)  ->  (a)  ->  (i)
    e.g. I.A.15, I.C.4.a.2, I.C.9.a.2, I.C.1.d.1.a.i

A line opens a section only when (1) it starts with an outline marker, (2) its title is bold and
(3) the marker is the next one expected at its level (or the first one of the next level down).
That rejects inline lists and the bold "narrative changes" text of each new edition. An ambiguous
"(i)" / "(v)" continues the letter list when that is the expected next letter, otherwise it starts
the roman level. Repeated page headers/footers and the table of contents (dot leaders) are dropped.

Output: data/build/ocg_<edition>.sqlite (sections + FTS5 over heading, path and text) and, next to it,
<stem>.emb.npy + <stem>.emb.ids.json (bge-small, same recipe as the ICD index, ADR 0001).
"""
import json
import os
import re
import sqlite3
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable, Dict, List, Optional

ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii", "xiv", "xv",
         "xvi", "xvii", "xviii", "xix", "xx"]
SECTION_ROMAN = ["I", "II", "III", "IV", "V", "VI"]
_SECTION = re.compile(r"^Section ([IVX]+)\.\s*(.*)$")
_APPENDIX = re.compile(r"^Appendix ([IVX]+)$")
_UPPER = re.compile(r"^([A-Z])\.\s+(.+)$")
_NUM_DOT = re.compile(r"^(\d{1,2})\.\s+(.+)$")
_LOWER = re.compile(r"^([a-z]{1,2})\.\s+(.+)$")
_NUM_PAREN = re.compile(r"^(\d{1,2})\)\s+(.+)$")
_PAREN = re.compile(r"^\(([a-z]{1,5})\)\s+(.+)$")
_DOT_LEADER = re.compile(r"\.{5,}")
_PAGE_NO = re.compile(r"^Page \d+ of \d+$")
FIRST = {1: "I", 2: "A", 3: "1", 4: "a", 5: "1", 6: "a", 7: "i"}
WRAP_FRACTION = 0.9           # a heading line reaching 90% of the page's text width continues below
EMBED_TEXT_CHARS = 1500


def _succ(level: int, m: str) -> Optional[str]:
    if level == 1:
        i = SECTION_ROMAN.index(m) if m in SECTION_ROMAN else -1
        return SECTION_ROMAN[i + 1] if 0 <= i < len(SECTION_ROMAN) - 1 else None
    if level in (3, 5):
        return str(int(m) + 1)
    if level == 7:
        i = ROMAN.index(m) if m in ROMAN else -1
        return ROMAN[i + 1] if 0 <= i < len(ROMAN) - 1 else None
    return chr(ord(m) + 1) if len(m) == 1 else None


def _interpretations(text: str):
    """[(level, marker, title)] a line could be; '(i)' is both a letter and a roman numeral."""
    out = []
    m = _SECTION.match(text)
    if m:
        return [(1, m.group(1), m.group(2))]
    for level, rx in ((2, _UPPER), (3, _NUM_DOT), (4, _LOWER), (5, _NUM_PAREN)):
        m = rx.match(text)
        if m:
            out.append((level, m.group(1), m.group(2)))
    m = _PAREN.match(text)
    if m:
        mk = m.group(1)
        if len(mk) == 1:
            out.append((6, mk, m.group(2)))
        if mk in ROMAN:
            out.append((7, mk, m.group(2)))
    return out


def _label(sec: Dict) -> str:
    mk = sec["marker"]
    return mk.replace(".", " ") if mk.startswith("Appendix") else f"Section {mk}"


def strip_repeated(lines: List[Dict], n_pages: int, min_fraction: float = 0.5) -> List[Dict]:
    """Drop running headers/footers (text, digits ignored, on >= min_fraction of pages) and
    'Page N of M' lines."""
    norm = lambda t: re.sub(r"\d+", "#", t.strip())
    pages = defaultdict(set)
    for l in lines:
        pages[norm(l["text"])].add(l["page"])
    limit = max(2, int(min_fraction * n_pages))
    return [l for l in lines if not _PAGE_NO.match(l["text"].strip()) and len(pages[norm(l["text"])]) < limit]


def parse_sections(lines: List[Dict], edition: str) -> List[Dict]:
    """Section rows in document order: section_id, heading, path, text, page, edition.
    Lines before the first 'Section I.' heading (title page, preamble, contents) are skipped."""
    page_max = defaultdict(float)
    for l in lines:
        page_max[l["page"]] = max(page_max[l["page"]], l["x1"])
    stack: List[Dict] = []                   # open sections, stack[i] is at level i + 1
    sections: List[Dict] = []
    last = {}                                # level -> last marker under the current parent
    cont_left = 0
    for l in lines:
        text = l["text"].strip()
        if not text or _DOT_LEADER.search(text):
            continue
        chosen = None
        app = _APPENDIX.match(text) if l.get("bold") else None
        if app:                                          # e.g. Appendix I (POA): its own top level
            chosen = (1, f"Appendix.{app.group(1)}", f"Appendix {app.group(1)}")
        elif l.get("bold"):
            options = []
            for level, mk, title in _interpretations(text):
                depth = len(stack)
                if level == 1:
                    ok = mk == (_succ(1, stack[0]["marker"]) if stack else "I")
                    rank = 0
                elif depth >= level - 1 >= 1:
                    if depth >= level:                               # continues this level's list
                        ok = mk == _succ(level, last[level])          # (also an ancestor's list)
                        rank = 0
                    else:                                            # opens the next level down
                        ok = mk == FIRST[level]
                        rank = 1
                else:
                    ok = False
                    rank = 9
                if ok:
                    options.append((rank, level, mk, title))
            if options:
                chosen = min(options)[1:]
        if chosen:
            level, mk, title = chosen
            del stack[level - 1:]
            for lv in list(last):
                if lv > level:
                    del last[lv]
            last[level] = mk
            parent = stack[-1] if stack else None
            sid = mk if level == 1 else f"{parent['section_id']}.{mk}"
            path = " > ".join(_label(s) if s["level"] == 1 else s["heading"] for s in stack)
            sec = {"section_id": sid, "heading": title.strip(), "path": path, "lines": [], "page": l["page"],
                   "edition": edition, "level": level, "marker": mk}
            stack.append(sec)
            sections.append(sec)
            cont_left = 2 if l["x1"] >= WRAP_FRACTION * page_max[l["page"]] else 0
            continue
        if not stack:
            continue
        cur = stack[-1]
        if cont_left and l.get("bold") and not cur["lines"]:
            cur["heading"] = f"{cur['heading']} {text}"
            cont_left = cont_left - 1 if l["x1"] >= WRAP_FRACTION * page_max[l["page"]] else 0
            continue
        cont_left = 0
        cur["lines"].append(text)
    out, seen = [], defaultdict(int)
    for s in sections:
        seen[s["section_id"]] += 1
        sid = s["section_id"] if seen[s["section_id"]] == 1 else f"{s['section_id']}~{seen[s['section_id']]}"
        out.append({"section_id": sid, "heading": s["heading"], "path": s["path"],
                    "text": " ".join(s["lines"]), "page": s["page"], "edition": s["edition"]})
    return out


def pdf_lines(pdf_path: Path) -> (List[Dict], int):
    """Every text line of the PDF with indentation and whether its title (after any outline
    marker) is bold."""
    import pdfplumber
    marker = re.compile(r"^(Section [IVX]+\.|\(?[A-Za-z0-9]{1,5}[\.\)])\s*")
    out = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        n = len(pdf.pages)
        for pno, page in enumerate(pdf.pages, 1):
            for l in page.extract_text_lines(return_chars=True):
                chars = [c for c in l["chars"] if c["text"].strip()]
                m = marker.match(l["text"])
                skip = len(m.group(1).replace(" ", "")) if m else 0
                title = chars[skip:] or chars
                bold = bool(title) and sum("Bold" in c["fontname"] for c in title) / len(title) >= 0.6
                out.append({"text": l["text"], "page": pno, "x0": float(l["x0"]), "x1": float(l["x1"]), "bold": bold})
    return out, n


def _embed_text(s: Dict) -> str:
    return f"{s['heading']}. {s['path']}. {s['text']}"[:EMBED_TEXT_CHARS]


def write_store(sections: List[Dict], build_dir: Path, db_name: str, edition: str,
                encoder: Optional[Callable[[List[str]], "object"]] = None, model_meta: Optional[Dict] = None) -> Dict:
    """Write the SQLite store (+ the embedding index when an encoder is given). Returns the
    manifest entry."""
    import numpy as np
    from src.coding.hybrid import sha256_file
    from src.terminology.ingest.common import now_iso

    build_dir = Path(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    db = build_dir / db_name
    tmp = build_dir / (db_name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(str(tmp))
    conn.executescript("""
        CREATE TABLE sections (section_id TEXT PRIMARY KEY, heading TEXT, path TEXT, text TEXT,
                               page INTEGER, edition TEXT);
        CREATE VIRTUAL TABLE sections_fts USING fts5(section_id UNINDEXED, heading, path, text);
    """)
    conn.executemany("INSERT INTO sections VALUES (?,?,?,?,?,?)",
                     [(s["section_id"], s["heading"], s["path"], s["text"], s["page"], s["edition"]) for s in sections])
    conn.executemany("INSERT INTO sections_fts VALUES (?,?,?,?)",
                     [(s["section_id"], s["heading"], s["path"], s["text"]) for s in sections])
    conn.commit()
    conn.close()
    os.replace(tmp, db)
    entry = {"edition": edition, "db": db_name, "count": len(sections), "db_sha256": sha256_file(db),
             "built_at": now_iso(), "embeddings": None}
    if encoder is not None:
        t0 = time.perf_counter()
        vec = np.asarray(encoder([_embed_text(s) for s in sections]), dtype=np.float32)
        vec /= np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-12)
        stem = db.stem
        vec_name, ids_name = f"{stem}.emb.npy", f"{stem}.emb.ids.json"
        np.save(build_dir / (vec_name + ".tmp.npy"), vec.astype(np.float16))
        (build_dir / (ids_name + ".tmp")).write_text(json.dumps([s["section_id"] for s in sections]), encoding="utf-8")
        os.replace(build_dir / (vec_name + ".tmp.npy"), build_dir / vec_name)
        os.replace(build_dir / (ids_name + ".tmp"), build_dir / ids_name)
        entry["embeddings"] = dict(model_meta or {}, file=vec_name, ids_file=ids_name, dim=int(vec.shape[1]),
                                   ids_sha256=sha256_file(build_dir / ids_name),
                                   text_recipe=f"heading. path. text (first {EMBED_TEXT_CHARS} chars)",
                                   seconds=round(time.perf_counter() - t0, 1))
    return entry


def build(source: Dict, build_dir: Path) -> Dict:
    """Parse the PDF named in sources.json["ocg"] and write store + index (fastembed bge-small)."""
    from src.coding.hybrid import sha256_file
    from src.config import settings

    pdf = settings.BASE_DIR / source["pdf"] if not Path(source["pdf"]).is_absolute() else Path(source["pdf"])
    if not pdf.exists():
        raise FileNotFoundError(f"{pdf} not found (see sources.json 'ocg')")
    if source.get("sha256") and sha256_file(pdf) != source["sha256"]:
        raise ValueError(f"{pdf} does not match the sha256 recorded in sources.json")
    lines, n_pages = pdf_lines(pdf)
    sections = parse_sections(strip_repeated(lines, n_pages), edition=source["edition"])

    import fastembed
    from fastembed import TextEmbedding
    from src.terminology.ingest.icd_embeddings import _model_file_sha
    cache_dir = Path(settings.ICD_EMBEDDING_CACHE_DIR)
    model = TextEmbedding(settings.ICD_EMBEDDING_MODEL, cache_dir=str(cache_dir), local_files_only=True)
    encoder = lambda texts: list(model.embed(texts, batch_size=16))
    meta = {"model": settings.ICD_EMBEDDING_MODEL, "model_file_sha256": _model_file_sha(cache_dir),
            "fastembed_version": fastembed.__version__}
    entry = write_store(sections, build_dir, source["db"], source["edition"], encoder=encoder, model_meta=meta)
    entry.update({"source_pdf": source["pdf"], "source_sha256": sha256_file(pdf), "pages": n_pages,
                  "url": source.get("url")})
    return entry
