"""
Document intake and OCR (E1). FSD 3.1 (M1), 3.2 (M2: FR-201..FR-204), BRD 8.1 (BR-001, BR-002).

Order of preference per page:
  1. Plain UTF-8 text: used as is.
  2. PDF page with a text layer: words and boxes from the text layer (pdfplumber), confidence 1.0.
  3. Image / scanned PDF page / TIFF frame: OCR with every installed engine (src/ocr/engines.py).

Gating (rule 13, FR-202): a word below OCR_CONFIDENCE_THRESHOLD (0.80) is flagged; drug names and
numerals need OCR_STRICT_MED_THRESHOLD (0.90). Words below OCR_ILLEGIBLE_BELOW are replaced by
"[illegible]" so that downstream extraction cannot use a guess. Nothing is ever auto-corrected:
fuzzy drug matches are attached as candidates that require confirmation (FR-204).
Ensemble (FR-203): with two or more engines, a token on which the engines disagree is flagged
with every reading. Crops (PNG) of flagged tokens are produced for reviewers.
"""
from __future__ import annotations

import hashlib
import io
import re
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageOps, ImageSequence
from pydantic import BaseModel

from src.config import settings
from src.ocr.engines import OCRWord, get_engines

ILLEGIBLE = "[illegible]"
MAX_PIXELS = 60_000_000          # decompression-bomb guard per page
MAX_PAGES = 50
MAX_CROPS = 100
CROP_PAD = 6


class OCRToken(BaseModel):
    text: str
    confidence: Optional[float]          # None for words only the vision LLM read (no calibrated score)
    bbox: List[float]                    # [x0, y0, x1, y1]; px for OCR pages, pt for PDF text layers
    page: int = 1
    start: int = 0                       # char offsets into the extracted text
    end: int = 0
    source: str = "text"                 # text | text_layer | ocr:<engine> | ensemble
    line: Optional[int] = None           # engine text-line id (reading order)
    flags: List[str] = []                # low_confidence | low_confidence_critical | illegible | engine_disagreement
    alternatives: List[str] = []         # other engines' readings
    candidates: List[Dict[str, Any]] = []  # fuzzy drug matches, requires_confirmation (FR-204)
    crop_id: Optional[str] = None        # sha256 of the PNG crop in the raw store
    read_as: Optional[str] = None        # original reading when replaced by [illegible]

    @property
    def is_uncertain(self) -> bool:
        return bool(self.flags)


class DocumentIntakeResult(BaseModel):
    document_id: str
    file_type: str
    sha256: str
    extracted_text: str
    mean_confidence: Optional[float]     # None when no OCR ran (never a made-up constant)
    tokens: List[OCRToken]
    uncertain_tokens_count: int
    quality_indicator: str               # high | acceptable | poor_review | not_assessed
    ocr_status: str = "ok"               # ok | ocr_unavailable | ocr_no_text | unreadable | too_large
    source: str = "text"                 # text | text_layer | ocr | mixed
    pages: int = 0
    engines: List[str] = []
    thresholds: Dict[str, float] = {}
    vision: Optional[Dict[str, Any]] = None   # vision-LLM status / audit metadata (no text)
    preprocessing: Optional[List[Dict[str, Any]]] = None  # per OCR'd page: rotated, deskew_degrees (F6)

    def flagged_tokens(self) -> List[OCRToken]:
        return [t for t in self.tokens if t.flags]


# Magic-byte signatures (FR-102). Type is decided by content, never by extension.
_MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
    (b"%PDF-", "pdf"),
]


def sniff_file_type(data: bytes) -> Optional[str]:
    """Returns png | jpeg | tiff | pdf | hl7v2 | fhir | docx | text, or None for anything else."""
    for sig, kind in _MAGIC:
        if data.startswith(sig):
            return kind
    from src.ingest.formats import sniff_structured
    structured = sniff_structured(data)
    if structured is not None:
        return structured or None              # "" = a ZIP that is not an acceptable DOCX
    if b"\x00" in data:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "text"


_DIGIT = re.compile(r"\d")
_ALPHA_WORD = re.compile(r"^[A-Za-z][A-Za-z\-]{3,}$")
_NORM = re.compile(r"[^0-9a-z]+")
# Common sig / instruction words that collide with RxNorm names or brands ("after" ~ Aftera,
# "water" = Water). They are never treated as drug names for the stricter 0.90 gate and get no
# drug candidates; the general 0.80 gate still applies to them.
SIG_WORDS = frozenset("""
after before meals meal food with without water milk juice take takes taking daily once twice thrice
morning evening night bedtime noon day days week weeks month months tablet tablets tab tabs capsule
capsules cap caps syrup drops drop spoon teaspoon tablespoon dose doses times every hours hour when
needed pain fever sos stat apply local oral orally mouth empty stomach then continue stop review
""".split())


def _norm(t: str) -> str:
    return _NORM.sub("", t.lower())


def _iou(a: List[float], b: List[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _group_lines(words: List[Any], box=lambda w: w.bbox) -> List[List[Any]]:
    """Reading order: cluster by vertical centre, then left to right."""
    lines: List[Tuple[float, float, List[Any]]] = []   # (centre, height, words)
    for w in sorted(words, key=lambda w: ((box(w)[1] + box(w)[3]) / 2, box(w)[0])):
        b = box(w)
        c, h = (b[1] + b[3]) / 2, max(1.0, b[3] - b[1])
        for i, (lc, lh, lw) in enumerate(lines):
            if abs(c - lc) <= max(h, lh) / 2:
                lw.append(w)
                lines[i] = ((lc * (len(lw) - 1) + c) / len(lw), max(lh, h), lw)
                break
        else:
            lines.append((c, h, [w]))
    lines.sort(key=lambda l: l[0])
    return [sorted(lw, key=lambda w: box(w)[0]) for _, _, lw in lines]


def _box_of(group: List[Any]) -> List[float]:
    return [min(t.bbox[0] for t in group), min(t.bbox[1] for t in group),
            max(t.bbox[2] for t in group), max(t.bbox[3] for t in group)]


def _xy_cut(groups: List[Tuple[List[float], List[Any]]], col_gap: float) -> List[List[Tuple[List[float], List[Any]]]]:
    """
    Recursive XY-cut over text-line boxes. A vertical (column) cut is taken only at a wide
    whitespace gap (>= col_gap); otherwise the block is cut horizontally at any vertical gap.
    Returns leaf blocks in reading order (top-to-bottom, columns left-to-right).
    """
    if len(groups) <= 1:
        return [groups]

    def runs(key_lo, key_hi, min_gap):
        items = sorted(groups, key=lambda g: g[0][key_lo])
        out, cur, hi = [], [items[0]], items[0][0][key_hi]
        for g in items[1:]:
            if g[0][key_lo] - hi >= min_gap:
                out.append(cur)
                cur, hi = [g], g[0][key_hi]
            else:
                cur.append(g)
                hi = max(hi, g[0][key_hi])
        out.append(cur)
        return out

    cols = runs(0, 2, col_gap)
    if len(cols) > 1:
        return [leaf for c in cols for leaf in _xy_cut(c, col_gap)]
    rows = runs(1, 3, 1e-6)
    if len(rows) > 1:
        return [leaf for r in rows for leaf in _xy_cut(r, col_gap)]
    return [groups]


_LABEL = re.compile(r"^[A-Za-z][A-Za-z /&().'-]{2,40}:$")


def _rows_of(groups) -> List[List[Any]]:
    """Groups of one column -> rows (tokens left to right), top to bottom."""
    return [[t for _, g in sorted(row, key=lambda g: g[0][0]) for t in g]
            for row in _group_lines(groups, box=lambda g: g[0])]


def _header_rows(groups) -> List[List[Tuple[List[float], List[Any]]]]:
    """Rows holding two or more printed section labels ("Examination:", "Provisional Diagnosis:")."""
    labels = [g for g in groups if _LABEL.match(" ".join(t.text for t in g[1]).strip())]
    rows = []
    for row in _group_lines(labels, box=lambda g: g[0]):
        row = sorted(row, key=lambda g: g[0][0])
        if len(row) >= 2:
            rows.append(row)
    return sorted(rows, key=lambda r: min(g[0][1] for g in r))


def _form_order(groups) -> Optional[List[List[Any]]]:
    """
    Form layout: printed labels on one row define the columns below them, down to the next label
    row. Handwriting often crosses the printed divider, so each line goes to the column where it
    STARTS. Returns None when the page has no such label rows.
    """
    hrows = _header_rows(groups)
    if not hrows:
        return None
    tops = [min(g[0][1] for g in r) for r in hrows]
    header_ids = {id(g) for r in hrows for g in r}
    out: List[List[Any]] = []
    region: Dict[int, List] = {}                     # each line goes to exactly one region (-1 = above)
    for g in groups:
        if id(g) in header_ids:
            continue
        centre = (g[0][1] + g[0][3]) / 2
        idx = max((i for i, t in enumerate(tops) if centre >= t), default=-1)
        if idx == -1 and g[0][3] > tops[0]:
            idx = 0                                  # starts just above the first label row
        region.setdefault(idx, []).append(g)
    out.extend(_xy_order(region.get(-1, [])))
    for i, row in enumerate(hrows):
        starts = [g[0][0] for g in row]
        members = region.get(i, [])
        for c, head in enumerate(row):
            lo = starts[c] if c else float("-inf")
            hi = starts[c + 1] if c + 1 < len(starts) else float("inf")
            out.append(list(head[1]))
            col = [g for g in members if lo <= g[0][0] < hi]
            out.extend(_rows_of(col))
    return out


def _xy_order(groups) -> List[List[Any]]:
    if not groups:
        return []
    heights = sorted(b[3] - b[1] for b, _ in groups)
    col_gap = 2.5 * max(1.0, heights[len(heights) // 2])
    out: List[Tuple[List[float], List[Any]]] = []      # (row box, tokens) in order
    last_single = False
    for leaf in _xy_cut(groups, col_gap):
        rows = _group_lines(leaf, box=lambda g: g[0])
        leaf_rows = []
        for row in rows:
            toks = [t for _, g in sorted(row, key=lambda g: g[0][0]) for t in g]
            leaf_rows.append((_box_of(toks), toks))
        # Single-row leaves side by side on the same row (pieces of one visual line) are re-joined.
        if len(leaf_rows) == 1 and out:
            pb, pt = out[-1]
            b, t = leaf_rows[0]
            overlap = min(pb[3], b[3]) - max(pb[1], b[1])
            if overlap > 0.5 * min(pb[3] - pb[1], b[3] - b[1]) and b[0] >= pb[2] - 1 and last_single:
                out[-1] = (_box_of(pt + t), pt + t)
                continue
        out.extend(leaf_rows)
        last_single = len(leaf_rows) == 1
    return [t for _, t in out]


def _reading_order(tokens: List[Any]) -> List[List[Any]]:
    """Tokens -> visual lines in reading order. Uses engine line ids when present; form layout
    (printed label rows) first, then whitespace-based XY-cut."""
    if not tokens:
        return []
    if all(t.line is not None for t in tokens):
        by_line: Dict[int, List[Any]] = {}
        for t in tokens:
            by_line.setdefault(t.line, []).append(t)
        groups = [(_box_of(g), sorted(g, key=lambda t: t.bbox[0])) for g in by_line.values()]
        form = _form_order(groups)
        if form is not None and sum(len(r) for r in form) == len(tokens):   # never drop OCR text
            return [r for r in form if r]
    else:
        groups = [(list(t.bbox), [t]) for t in tokens]
    return _xy_order(groups)


def _assemble(page_lines: List[List[List[Any]]]) -> Tuple[str, List[Any]]:
    """Pages of lines of tokens -> text with char offsets recorded on each token."""
    parts: List[str] = []
    tokens: List[Any] = []
    pos = 0
    for pno, lines in enumerate(page_lines):
        if pno:
            parts.append("\n\n")
            pos += 2
        for li, line in enumerate(lines):
            if li:
                parts.append("\n")
                pos += 1
            for wi, t in enumerate(line):
                if wi:
                    parts.append(" ")
                    pos += 1
                t.start, t.end = pos, pos + len(t.text)
                parts.append(t.text)
                pos = t.end
                tokens.append(t)
    return "".join(parts), tokens


def _mean_conf(tokens: List[Any]) -> Optional[float]:
    vals = [t.confidence for t in tokens if t.confidence is not None]
    return round(sum(vals) / len(vals), 4) if vals else (1.0 if not tokens else None)


class DocumentProcessor:
    def __init__(self, confidence_threshold: Optional[float] = None, med_threshold: Optional[float] = None,
                 engines: Optional[list] = None, rx_catalog=None):
        self.conf_threshold = confidence_threshold if confidence_threshold is not None else settings.OCR_CONFIDENCE_THRESHOLD
        self.med_threshold = med_threshold if med_threshold is not None else settings.OCR_STRICT_MED_THRESHOLD
        self.illegible_below = settings.OCR_ILLEGIBLE_BELOW
        self._engines = engines
        self._rx = rx_catalog

    # ------------------------------------------------------------------ helpers
    @property
    def rx(self):
        if self._rx is None:
            from src.terminology.loader import get_rxnorm_catalog
            self._rx = get_rxnorm_catalog()
        return self._rx

    def engines(self) -> list:
        return list(self._engines) if self._engines is not None else get_engines()

    def calculate_sha256(self, file_bytes: bytes) -> str:
        return hashlib.sha256(file_bytes).hexdigest()

    def _is_drug_like(self, text: str) -> bool:
        if not _ALPHA_WORD.match(text) or text.lower() in SIG_WORDS:
            return False
        try:
            return bool(self.rx.lookup_exact(text)) or bool(self.rx.fuzzy_candidates(text, limit=1, min_score=85))
        except Exception:
            return False

    def _gate(self, tok: OCRToken) -> None:
        """Applies FR-202 confidence gating in place. Never changes a legible reading."""
        c = tok.confidence
        if c < self.illegible_below:
            tok.read_as, tok.text = tok.text, ILLEGIBLE
            tok.flags.append("illegible")
            return
        if c < self.conf_threshold:
            tok.flags.append("low_confidence")
        elif c < self.med_threshold and (_DIGIT.search(tok.text) or self._is_drug_like(tok.text)):
            tok.flags.append("low_confidence_critical")
        if tok.flags and _ALPHA_WORD.match(tok.text) and tok.text.lower() not in SIG_WORDS:
            try:
                tok.candidates = [dict(x, requires_confirmation=True)
                                  for x in self.rx.fuzzy_candidates(tok.text, limit=3, min_score=80)]
            except Exception:
                tok.candidates = []

    # ------------------------------------------------------------------ OCR of one page image
    def _ocr_page(self, image: Image.Image, engines: list) -> List[OCRToken]:
        readings = [(e.name, e.recognize(image)) for e in engines]
        primary_name, primary = readings[0]
        tokens: List[OCRToken] = []
        for w in primary:
            tok = OCRToken(text=w.text, confidence=float(w.confidence), bbox=list(w.bbox), source=f"ocr:{primary_name}",
                           line=w.line)
            agreed = False
            for name, words in readings[1:]:
                best = max(words, key=lambda o: _iou(w.bbox, o.bbox), default=None)
                if best is None or _iou(w.bbox, best.bbox) < 0.3:
                    continue
                if _norm(best.text) == _norm(w.text):
                    tok.confidence = max(tok.confidence, float(best.confidence))
                    agreed = True
                else:
                    tok.alternatives.append(best.text)
            if tok.alternatives:
                tok.flags.append("engine_disagreement")
            elif agreed:
                tok.source = "ensemble"
            tokens.append(tok)
        for t in tokens:
            self._gate(t)
        return tokens

    def _oriented_ocr(self, image: Image.Image, engines: list):
        """F6: deskew, and for a sideways page OCR both 90 and 270 degrees and keep the more
        confident reading. Returns (image used, tokens, preprocessing info)."""
        if not settings.OCR_PREPROCESS:
            return image, self._ocr_page(image, engines), {"rotated": 0, "deskew_degrees": 0.0}
        from src.ocr.preprocess import is_sideways, normalize_page
        candidates = [(0, image)]
        if is_sideways(image):
            candidates = [(r, image.rotate(r, expand=True, fillcolor="white")) for r in (90, 270)]
        best = None
        for rot, im in candidates:
            im, info = normalize_page(im)
            info["rotated"] = rot
            toks = self._ocr_page(im, engines)
            score = sum(t.confidence or 0.0 for t in toks)
            if best is None or score > best[0]:
                best = (score, im, toks, info)
        return best[1], best[2], best[3]

    def _crop(self, image: Image.Image, bbox: List[float]) -> bytes:
        x0, y0, x1, y1 = bbox
        box = (max(0, int(x0) - CROP_PAD), max(0, int(y0) - CROP_PAD),
               min(image.width, int(x1) + CROP_PAD), min(image.height, int(y1) + CROP_PAD))
        buf = io.BytesIO()
        image.crop(box).save(buf, "PNG")
        return buf.getvalue()

    # ------------------------------------------------------------------ page sources
    def _image_pages(self, data: bytes) -> List[Image.Image]:
        img = Image.open(io.BytesIO(data))
        pages = []
        for i, frame in enumerate(ImageSequence.Iterator(img)):
            if i >= MAX_PAGES:
                break
            if frame.width * frame.height > MAX_PIXELS:
                raise ValueError("too_large")
            pages.append(ImageOps.exif_transpose(frame.copy()).convert("RGB"))
        return pages

    def _pdf_pages(self, data: bytes):
        """Yields ('text_layer', words) or ('image', PIL image) per page."""
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for i, page in enumerate(pdf.pages):
                if i >= MAX_PAGES:
                    break
                words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
                if sum(len(w["text"]) for w in words) >= settings.OCR_TEXT_LAYER_MIN_CHARS:
                    yield "text_layer", [OCRToken(text=w["text"], confidence=1.0, source="text_layer",
                                                  bbox=[float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])])
                                         for w in words]
                else:
                    img = page.to_image(resolution=settings.OCR_RENDER_DPI).original.convert("RGB")
                    if img.width * img.height > MAX_PIXELS:
                        raise ValueError("too_large")
                    yield "image", img

    # ------------------------------------------------------------------ main entry
    def extract_with_crops(self, file_bytes: bytes, kind: str, filename: str,
                           tenant_id: Optional[str] = None) -> Tuple[str, DocumentIntakeResult, Dict[str, bytes]]:
        sha = self.calculate_sha256(file_bytes)
        base = dict(document_id=f"doc-{sha[:8]}", file_type=kind, sha256=sha,
                    thresholds={"general": self.conf_threshold, "drug_or_numeral": self.med_threshold,
                                "illegible_below": self.illegible_below})
        if kind == "text":
            text = file_bytes.decode("utf-8")
            return text, DocumentIntakeResult(**base, extracted_text=text, mean_confidence=1.0, tokens=[],
                                              uncertain_tokens_count=0, quality_indicator="high", source="text",
                                              pages=1), {}

        engines = self.engines()
        page_tokens: List[List[OCRToken]] = []
        sources = set()
        try:
            if kind == "pdf":
                pages = list(self._pdf_pages(file_bytes))
            elif kind in ("png", "jpeg", "tiff"):
                pages = [("image", im) for im in self._image_pages(file_bytes)]
            else:
                pages = []
        except ValueError as e:
            status = "too_large" if str(e) == "too_large" else "unreadable"
            return "", self._empty(base, status), {}
        except Exception:
            return "", self._empty(base, "unreadable"), {}

        if any(kind_ == "image" for kind_, _ in pages) and not engines:
            return "", self._empty(base, "ocr_unavailable", pages=len(pages)), {}

        images: Dict[int, Image.Image] = {}
        preprocessing: List[Dict[str, Any]] = []
        for pno, (src, payload) in enumerate(pages, 1):
            if src == "text_layer":
                toks = payload
                sources.add("text_layer")
            else:
                payload, toks, info = self._oriented_ocr(payload, engines)
                info["page"] = pno
                preprocessing.append(info)
                sources.add("ocr")
                images[pno] = payload
            for t in toks:
                t.page = pno
            page_tokens.append(toks)

        page_lines = [_reading_order(toks) for toks in page_tokens]
        text, tokens = _assemble(page_lines)
        if not text.strip() or all(t.text == ILLEGIBLE for t in tokens):
            return "", self._empty(base, "ocr_no_text", pages=len(pages), engines=[e.name for e in engines]), {}

        ocr_toks = [t for t in tokens if t.source != "text_layer"]
        flagged_ocr = sum(1 for t in ocr_toks if t.flags)
        mean = _mean_conf(ocr_toks)
        quality = "high" if (mean or 0) >= 0.95 and not flagged_ocr else \
            "acceptable" if (mean or 0) >= self.conf_threshold else "poor_review"
        used = [e.name for e in engines] if "ocr" in sources else []

        # Handwriting: optional vision-LLM transcription (gated; see src/ocr/vision_llm.py)
        vision_meta = None
        if images:
            from src.ocr import vision_llm
            status = vision_llm.gate_status(tenant_id)
            if status is None:
                share = flagged_ocr / max(1, len(ocr_toks))
                if not (settings.VISION_LLM_MODE == "always" or quality == "poor_review"
                        or share > settings.VISION_LLM_TRIGGER_FLAGGED_SHARE):
                    status = "not_needed"
            if status is None:
                new_lines, vision_meta = self._vision(images, page_tokens, text, tokens)
                if new_lines is not None:
                    page_lines = [new_lines.get(pno, lines) for pno, lines in enumerate(page_lines, 1)]
                    text, tokens = _assemble(page_lines)
                    sources = (sources - {"ocr"}) | {"vision_llm"}
                    used = used + [f"vision_llm:{vision_meta['served_by'] or settings.VISION_LLM_MODEL}"]
                    quality = "vision_transcribed"
                    mean = _mean_conf([t for t in tokens if t.source != "text_layer"])
            elif status != "disabled":
                vision_meta = {"status": status, "sent": False}

        crops: Dict[str, bytes] = {}
        for t in tokens:
            if t.flags and t.bbox and t.page in images and len(crops) < MAX_CROPS:
                png = self._crop(images[t.page], t.bbox)
                cid = hashlib.sha256(png).hexdigest()
                crops[cid] = png
                t.crop_id = cid
        flagged = sum(1 for t in tokens if t.flags)
        source = "mixed" if len(sources) > 1 else next(iter(sources), "text_layer")
        return text, DocumentIntakeResult(**base, extracted_text=text, mean_confidence=mean, tokens=tokens,
                                          uncertain_tokens_count=flagged, quality_indicator=quality, source=source,
                                          pages=len(pages), engines=used, vision=vision_meta,
                                          preprocessing=preprocessing or None), crops

    # ------------------------------------------------------------------ vision LLM (handwriting)
    def _vision(self, images: Dict[int, Image.Image], page_tokens: List[List[OCRToken]], text: str,
                tokens: List[OCRToken]):
        """Returns ({page: lines}, meta) on success, or (None, meta) when any page fails."""
        from src.ocr import vision_llm
        phi = vision_llm.phi_token_ids(text, tokens) if settings.VISION_LLM_REDACT_PHI else set()
        meta: Dict[str, Any] = {"status": "ok", "sent": True, "model": settings.VISION_LLM_MODEL, "pages": [],
                                "redacted_regions": 0, "request_id": None, "served_by": None}
        out: Dict[int, List[List[OCRToken]]] = {}
        for pno, image in sorted(images.items()):
            boxes = [t.bbox for t in page_tokens[pno - 1] if id(t) in phi and t.bbox]
            meta["redacted_regions"] += len(boxes)
            try:
                tr, m = vision_llm.transcribe(vision_llm.redact(image, boxes))
            except vision_llm.VisionError as e:
                meta.update(status=str(e))
                return None, meta
            meta["pages"].append({"page": pno, "image_sha256": m["image_sha256"], "request_id": m.get("request_id"),
                                  "lines": len(tr.lines), "handwriting_present": tr.handwriting_present})
            meta["request_id"] = meta["request_id"] or m.get("request_id")
            meta["served_by"] = meta["served_by"] or m.get("served_by")
            out[pno] = self._vision_lines(tr, page_tokens[pno - 1], pno)
        return out, meta

    def _vision_lines(self, tr, local: List[OCRToken], pno: int) -> List[List[OCRToken]]:
        """LLM lines -> tokens, cross-checked with the local OCR words of the same page."""
        from src.ocr.vision_llm import ILLEGIBLE as V_ILLEGIBLE, REDACTED
        pool: Dict[str, List[OCRToken]] = {}
        for t in local:
            pool.setdefault(_norm(t.read_as or t.text), []).append(t)
        lines: List[List[OCRToken]] = []
        for li, line in enumerate(tr.lines):
            unsure = {_norm(w) for w in line.uncertain_words}
            row: List[OCRToken] = []
            for w in line.text.split():
                if w in (V_ILLEGIBLE, ILLEGIBLE):
                    row.append(OCRToken(text=ILLEGIBLE, confidence=None, bbox=[], page=pno, line=li,
                                        source="vision_llm", flags=["illegible"]))
                    continue
                if w == REDACTED:
                    row.append(OCRToken(text=w, confidence=None, bbox=[], page=pno, line=li, source="vision_llm"))
                    continue
                key = _norm(w)
                match = pool[key].pop(0) if key and pool.get(key) else None
                critical = bool(_DIGIT.search(w)) or self._is_drug_like(w.strip(".,;:()"))
                flags: List[str] = []
                if match is not None:
                    tok = OCRToken(text=w, confidence=match.confidence, bbox=list(match.bbox), page=pno, line=li,
                                   source="vision_llm+ocr")
                    if critical and (match.confidence or 0) < self.illegible_below:
                        flags.append("llm_unverified_critical")       # local reading too weak to corroborate
                else:
                    tok = OCRToken(text=w, confidence=None, bbox=[], page=pno, line=li, source="vision_llm")
                    if critical:
                        flags.append("llm_unverified_critical")
                if key in unsure:
                    flags.append("llm_uncertain")
                tok.flags = flags
                word = w.strip(".,;:()")
                if flags and _ALPHA_WORD.match(word) and word.lower() not in SIG_WORDS:
                    try:
                        tok.candidates = [dict(x, requires_confirmation=True)
                                          for x in self.rx.fuzzy_candidates(word, limit=3, min_score=80)]
                    except Exception:
                        tok.candidates = []
                row.append(tok)
            if row:
                lines.append(row)
        return lines

    def _empty(self, base: Dict[str, Any], status: str, pages: int = 0, engines: Optional[List[str]] = None) -> DocumentIntakeResult:
        return DocumentIntakeResult(**base, extracted_text="", mean_confidence=None, tokens=[], uncertain_tokens_count=0,
                                    quality_indicator="not_assessed", ocr_status=status, source="ocr", pages=pages,
                                    engines=engines or [])

    def extract(self, file_bytes: bytes, kind: str, filename: str) -> Tuple[str, DocumentIntakeResult]:
        text, intake, _ = self.extract_with_crops(file_bytes, kind, filename)
        return text, intake

    def extract_text_from_bytes(self, file_bytes: bytes, filename: str) -> Tuple[str, DocumentIntakeResult]:
        """Backward-compatible wrapper: sniffs the type from content."""
        kind = sniff_file_type(file_bytes) or "unknown"
        return self.extract(file_bytes, kind, filename)
