"""
OCR engines (E1, FR-201/FR-203). All engines run locally; no image or text leaves the host.

- RapidOCREngine: PaddleOCR PP-OCR models via ONNX Runtime (`rapidocr`, Apache-2.0). Models ship
  inside the wheel; no download at runtime. Word-level boxes and scores.
- TesseractEngine: optional second engine for ensemble voting; used only when both `pytesseract`
  and the Tesseract binary are installed.

Handwriting: neither engine is a handwriting recogniser. Handwritten input usually yields low
confidence and is therefore flagged for review (never guessed). A handwriting model (e.g. TrOCR)
needs approval of the data agreement and the torch install (open questions).
"""
from __future__ import annotations

import shutil
import threading
from typing import List, Optional

from PIL import Image
from pydantic import BaseModel

from src.config import settings


class OCRWord(BaseModel):
    text: str
    confidence: float                # 0..1
    bbox: List[float]                # [x0, y0, x1, y1] in pixels of the image passed to recognize()
    line: Optional[int] = None       # engine's text-line id (used for reading order), if known


class RapidOCREngine:
    """
    Small photos (long side < OCR_UPSCALE_BELOW_PX) are OCR'd on an upscaled copy
    (OCR_UPSCALE_FACTOR, default 2x); boxes are mapped back to original pixels. On a real
    handwritten emergency slip this cut words below 0.5 confidence from 9% to 3%.
    Model sizes: OCR_RAPIDOCR_DET_MODEL / OCR_RAPIDOCR_REC_MODEL = small (bundled, ~9 s per photo
    on a laptop CPU) or medium (downloaded once; better on handwriting but ~50-140 s per page on CPU,
    intended for GPU hosts).
    """
    name = "rapidocr"
    _lock = threading.Lock()
    _engines: dict = {}

    def available(self) -> bool:
        try:
            import rapidocr  # noqa: F401
            return True
        except Exception:
            return False

    def _get(self):
        key = (settings.OCR_RAPIDOCR_DET_MODEL, settings.OCR_RAPIDOCR_REC_MODEL)
        with RapidOCREngine._lock:
            if key not in RapidOCREngine._engines:
                import logging
                from rapidocr import RapidOCR
                from rapidocr.utils.typings import ModelType, OCRVersion
                RapidOCREngine._engines[key] = RapidOCR(params={
                    "Global.log_level": "warning",
                    "Det.ocr_version": OCRVersion.PPOCRV6, "Det.model_type": ModelType(key[0]),
                    "Rec.ocr_version": OCRVersion.PPOCRV6, "Rec.model_type": ModelType(key[1])})
                logging.getLogger("RapidOCR").setLevel(logging.WARNING)
            return RapidOCREngine._engines[key]

    def _raw(self, image: Image.Image) -> List[OCRWord]:
        import numpy as np
        out = self._get()(np.array(image.convert("RGB")), return_word_box=True)
        words: List[OCRWord] = []
        if not getattr(out, "txts", None):          # nothing detected (empty word_results has another shape)
            return words
        for li, line in enumerate(getattr(out, "word_results", None) or ()):
            for item in line or ():
                if not isinstance(item, (tuple, list)) or len(item) != 3:
                    continue
                text, score, box = item
                if not str(text).strip():
                    continue
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                words.append(OCRWord(text=str(text).strip(), confidence=float(score), line=li,
                                     bbox=[float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))]))
        return words

    def recognize(self, image: Image.Image) -> List[OCRWord]:
        f = settings.OCR_UPSCALE_FACTOR if max(image.size) < settings.OCR_UPSCALE_BELOW_PX else 1.0
        work = image.resize((round(image.width * f), round(image.height * f)), Image.LANCZOS) if f != 1.0 else image
        words = self._raw(work)
        if f != 1.0:
            for w in words:
                w.bbox = [v / f for v in w.bbox]
        return words


class TesseractEngine:
    name = "tesseract"

    def available(self) -> bool:
        try:
            import pytesseract  # noqa: F401
        except Exception:
            return False
        return shutil.which("tesseract") is not None

    def recognize(self, image: Image.Image) -> List[OCRWord]:
        import pytesseract
        d = pytesseract.image_to_data(image.convert("RGB"), output_type=pytesseract.Output.DICT)
        words = []
        for i, t in enumerate(d["text"]):
            conf = float(d["conf"][i])
            if not t.strip() or conf < 0:
                continue
            x, y, w, h = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
            words.append(OCRWord(text=t.strip(), confidence=conf / 100.0, bbox=[x, y, x + w, y + h]))
        return words


_REGISTRY = {"rapidocr": RapidOCREngine, "tesseract": TesseractEngine}
_override: Optional[list] = None


def override_engines(engines: Optional[list]) -> None:
    """Tests / tools: force a specific engine list (None restores configuration)."""
    global _override
    _override = engines


def get_engines() -> list:
    """Configured engines that are actually installed, in priority order (first = primary)."""
    if _override is not None:
        return list(_override)
    out = []
    for name in settings.OCR_ENGINES:
        cls = _REGISTRY.get(name)
        if cls is not None:
            eng = cls()
            if eng.available():
                out.append(eng)
    return out
