"""
Page-image pre-processing before OCR (F6, FSD M2: "deskew ... orientation detection").

Both checks use the projection profile of a binarised (Otsu), downscaled copy of the page:
text lines make the row sums peaky, so the sum of squared row sums is largest when the lines are
horizontal.

- Skew: the angle in [-MAX_SKEW, MAX_SKEW] that maximises the score (coarse 0.5 degree steps,
  then 0.1). Corrections under MIN_SKEW are skipped: resampling would only blur the text.
- Sideways: if the column profile is much peakier than the row profile, the lines run vertically.
  Whether the page needs 90 or 270 degrees cannot be told from the profile, so the caller OCRs
  both and keeps the more confident reading. 180 degrees is not detected here (the OCR engine's
  per-line direction classifier handles upside-down lines).
- Pages with almost no ink, or mostly ink (photos), are left untouched.

EXIF orientation is applied earlier, when the image is decoded (ImageOps.exif_transpose).
OCR bounding boxes and reviewer crops refer to the corrected page image.
"""
from __future__ import annotations

from typing import Dict, Tuple

import numpy as np
from PIL import Image

MAX_SIDE = 1000
MAX_SKEW, MIN_SKEW = 12.0, 0.75
SIDEWAYS_RATIO = 1.8
INK_MIN, INK_MAX = 0.002, 0.35


def _mask(img: Image.Image) -> np.ndarray:
    g = img.convert("L")
    scale = min(1.0, MAX_SIDE / max(g.size))
    if scale < 1.0:
        g = g.resize((max(1, int(g.width * scale)), max(1, int(g.height * scale))), Image.BILINEAR)
    a = np.asarray(g, dtype=np.uint8)
    try:
        import cv2
        _, m = cv2.threshold(a, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        return m.astype(np.float32)
    except ImportError:                              # numpy fallback: mean threshold
        return (a < a.mean() - 0.5 * a.std()).astype(np.float32)


def _has_text_ink(m: np.ndarray) -> bool:
    return INK_MIN <= float(m.mean()) <= INK_MAX


def _score(m: np.ndarray) -> float:
    rows = m.sum(axis=1)
    total = float(rows.sum()) or 1.0
    return float((rows ** 2).sum()) / (total * total)


def _rotate_mask(m: np.ndarray, deg: float) -> np.ndarray:
    import cv2
    h, w = m.shape
    rad = np.deg2rad(abs(deg))
    nw, nh = int(w * np.cos(rad) + h * np.sin(rad)) + 2, int(h * np.cos(rad) + w * np.sin(rad)) + 2
    mat = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    mat[0, 2] += (nw - w) / 2
    mat[1, 2] += (nh - h) / 2
    return cv2.warpAffine(m, mat, (nw, nh), flags=cv2.INTER_NEAREST, borderValue=0)


def estimate_skew(img: Image.Image) -> float:
    """Degrees to pass to Image.rotate (counter-clockwise positive) to make text lines horizontal."""
    m = _mask(img)
    if not _has_text_ink(m):
        return 0.0
    try:
        import cv2  # noqa: F401
    except ImportError:
        return 0.0
    best, best_s = 0.0, _score(m)
    for a in np.arange(-MAX_SKEW, MAX_SKEW + 0.01, 0.5):
        s = _score(_rotate_mask(m, float(a)))
        if s > best_s:
            best, best_s = float(a), s
    for a in np.arange(best - 0.4, best + 0.41, 0.1):
        s = _score(_rotate_mask(m, float(a)))
        if s > best_s:
            best, best_s = float(a), s
    return round(best, 1)


def is_sideways(img: Image.Image) -> bool:
    m = _mask(img)
    if not _has_text_ink(m):
        return False
    return _score(m.T) > SIDEWAYS_RATIO * _score(m)


def normalize_page(img: Image.Image) -> Tuple[Image.Image, Dict]:
    """Deskews an upright page. Returns (image, {"rotated": 0, "deskew_degrees": angle})."""
    angle = estimate_skew(img)
    if abs(angle) < MIN_SKEW:
        return img, {"rotated": 0, "deskew_degrees": 0.0}
    out = img.rotate(angle, expand=True, fillcolor="white", resample=Image.BICUBIC)
    return out, {"rotated": 0, "deskew_degrees": angle}
