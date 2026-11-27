"""
Phase F6: page-image pre-processing before OCR (FSD M2 "deskew ... orientation detection").

- Skew of a few degrees (phone photo) is measured from the text-line projection profile and
  corrected; tiny angles are left alone (resampling would only blur).
- A page lying on its side is detected (text lines run vertically); both 90 and 270 degree
  rotations are OCR'd and the reading with the higher total confidence is kept.
- Blank pages and photos without text lines are not touched.
- What was done is recorded per page in the intake (`preprocessing`).
"""
import io

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from src.ocr import engines as ocr_engines
from src.ocr.engines import OCRWord
from src.ocr.preprocess import estimate_skew, is_sideways, normalize_page
from src.ocr.processor import DocumentProcessor

LINES = ["Diagnosis: Essential hypertension", "Tab Amlodipine 5 mg OD x 30 days",
         "Tab Metformin 500 mg BD after meals", "Review after two weeks with BP chart"]


def page(lines=LINES, size=(1100, 520)) -> Image.Image:
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("arial.ttf", 34)
    except OSError:
        f = ImageFont.load_default()
    for i, t in enumerate(lines):
        d.text((40, 40 + 110 * i), t, fill="black", font=f)
    return img


def rotated(img, deg):
    return img.rotate(deg, expand=True, fillcolor="white", resample=Image.BICUBIC)


@pytest.mark.parametrize("deg", [4, -6, 9])
def test_skew_is_measured(deg):
    est = estimate_skew(rotated(page(), deg))
    assert est == pytest.approx(-deg, abs=0.6)          # correction angle undoes the skew


def test_straight_page_is_left_alone():
    img = page()
    out, info = normalize_page(img)
    assert info == {"rotated": 0, "deskew_degrees": 0.0} and out is img


def test_skewed_page_is_straightened():
    out, info = normalize_page(rotated(page(), 6))
    assert info["deskew_degrees"] == pytest.approx(-6, abs=0.6)
    assert abs(estimate_skew(out)) < 0.6


def test_sideways_page_is_detected():
    assert is_sideways(rotated(page(), 90)) and is_sideways(rotated(page(), 270))
    assert not is_sideways(page())


def test_blank_page_untouched():
    blank = Image.new("RGB", (800, 600), "white")
    out, info = normalize_page(blank)
    assert out is blank and info == {"rotated": 0, "deskew_degrees": 0.0}


class OrientationAwareEngine:
    """Fake OCR: confident only when the page is upright (wide), i.e. after the right rotation."""
    name = "fake-orient"

    def __init__(self):
        self.seen = []

    def available(self):
        return True

    def recognize(self, image):
        self.seen.append(image.size)
        # the upright page has dark text near the top-left; a wrong rotation puts it elsewhere
        g = image.convert("L").crop((0, 0, image.width // 2, image.height // 3))
        dark = int((np.asarray(g) < 128).sum())
        conf = 0.97 if image.width > image.height and dark > 200 else 0.30
        return [OCRWord(text="Amlodipine", confidence=conf, bbox=[40, 150, 260, 190], line=0)]


def test_sideways_upload_is_rotated_before_ocr():
    eng = OrientationAwareEngine()
    ocr_engines.override_engines([eng])
    try:
        buf = io.BytesIO()
        rotated(page(), 90).save(buf, "PNG")
        text, intake, _ = DocumentProcessor().extract_with_crops(buf.getvalue(), "png", "rx.png")
    finally:
        ocr_engines.override_engines(None)
    assert intake.preprocessing and intake.preprocessing[0]["rotated"] in (90, 270)
    assert intake.tokens[0].confidence == pytest.approx(0.97)
    assert all(w > h for w, h in eng.seen[-1:])


@pytest.mark.skipif(not ocr_engines.RapidOCREngine().available(), reason="rapidocr not installed")
def test_rapidocr_reads_a_skewed_photo():
    ocr_engines.override_engines(None)
    buf = io.BytesIO()
    rotated(page(), 7).save(buf, "PNG")
    text, intake, _ = DocumentProcessor(engines=[ocr_engines.RapidOCREngine()]).extract_with_crops(
        buf.getvalue(), "png", "rx.png")
    assert "Amlodipine" in text and "Metformin" in text
    assert intake.preprocessing[0]["deskew_degrees"] == pytest.approx(-7, abs=0.6)
