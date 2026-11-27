"""
Phase E1: OCR intake (FR-201..FR-204, BR-001/002, rule 13).

- Digital PDFs use the text layer first; OCR runs only for pages without one.
- Word-level confidence gating: < 0.80 flagged, < 0.90 for drug names and numerals; very low
  confidence is marked [illegible] (never guessed). Text is never auto-corrected.
- Fuzzy drug candidates are attached to flagged tokens and require confirmation (FR-204).
- Ensemble: when two engines disagree on a token it is flagged with both readings (FR-203).
- Multi-page TIFF / scanned PDF pages; crops of flagged tokens for reviewers (FR-202).
- Any flagged token routes the document to hold_verify_prescriber.
"""
import io
from typing import List

import pytest
from PIL import Image, ImageDraw, ImageFont

from src.ocr import engines as ocr_engines
from src.ocr.engines import OCRWord
from src.ocr.processor import DocumentProcessor, sniff_file_type
from tests.helpers import auth_client


# ------------------------------------------------------------------ fixtures / fakes
class FakeEngine:
    """Returns scripted words; `pages` is a list (one entry per page/image call)."""
    def __init__(self, pages: List[List[OCRWord]], name: str = "fake"):
        self.name = name
        self.pages = pages
        self.calls = 0

    def available(self) -> bool:
        return True

    def recognize(self, image: Image.Image) -> List[OCRWord]:
        words = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return words


def W(text, conf, x0, y0, x1=None, y1=None):
    return OCRWord(text=text, confidence=conf, bbox=[x0, y0, x1 if x1 is not None else x0 + 60, y1 if y1 is not None else y0 + 30])


def png(size=(800, 300), text_lines=()):
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("arial.ttf", 36)
    except OSError:
        f = ImageFont.load_default()
    for i, t in enumerate(text_lines):
        d.text((20, 20 + 70 * i), t, fill="black", font=f)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def text_pdf(lines) -> bytes:
    """Minimal one-page PDF with a real text layer (Helvetica)."""
    content = "BT /F1 14 Tf 50 750 Td 18 TL " + " ".join(f"({l}) Tj T*" for l in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


RX_LINE = [W("Tab", 0.99, 10, 10), W("Metformin", 0.99, 80, 10, 240), W("500mg", 0.99, 250, 10, 330), W("BD", 0.99, 340, 10, 380)]
DX_LINE = [W("Diagnosis:", 0.99, 10, 60, 150), W("Type", 0.99, 160, 60), W("2", 0.99, 230, 60, 250),
           W("diabetes", 0.99, 260, 60, 380), W("mellitus", 0.99, 390, 60, 500)]


@pytest.fixture
def use_engines():
    def _set(*engines):
        ocr_engines.override_engines(list(engines))
    yield _set
    ocr_engines.override_engines(None)


# ------------------------------------------------------------------ unit: processor
def test_digital_pdf_uses_text_layer_without_ocr(use_engines):
    fake = FakeEngine([[]])
    use_engines(fake)
    data = text_pdf(["Diagnosis: Essential hypertension", "Tab Amlodipine 5mg OD"])
    assert sniff_file_type(data) == "pdf"
    text, intake, crops = DocumentProcessor().extract_with_crops(data, "pdf", "rx.pdf")
    assert "Essential hypertension" in text and "Amlodipine 5mg OD" in text
    assert fake.calls == 0
    assert intake.ocr_status == "ok" and intake.source == "text_layer" and intake.pages == 1
    assert all(t.source == "text_layer" and not t.flags for t in intake.tokens)


def test_lines_are_reassembled_in_reading_order(use_engines):
    use_engines(FakeEngine([list(reversed(DX_LINE)) + list(reversed(RX_LINE))]))
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    assert text.splitlines()[0] == "Tab Metformin 500mg BD"
    assert text.splitlines()[1] == "Diagnosis: Type 2 diabetes mellitus"
    for t in intake.tokens:  # char offsets point into the assembled text
        assert text[t.start:t.end] == t.text


def test_confidence_gating_never_corrects(use_engines):
    words = [W("Tab", 0.95, 10, 10), W("Metformin", 0.85, 80, 10, 240), W("500mg", 0.88, 250, 10, 330),
             W("after", 0.82, 340, 10, 400), W("meals", 0.70, 410, 10, 480), W("qzx", 0.30, 490, 10, 540)]
    use_engines(FakeEngine([words]))
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    by = {t.text: t for t in intake.tokens}
    assert "low_confidence_critical" in by["Metformin"].flags      # drug name < 0.90
    assert "low_confidence_critical" in by["500mg"].flags          # numeral < 0.90
    assert not by["after"].flags                                    # general word >= 0.80
    assert "low_confidence" in by["meals"].flags
    assert "Metformin" in text and "500mg" in text                  # kept as read, not corrected
    assert "qzx" not in text and "[illegible]" in text              # never guessed
    assert "illegible" in by["[illegible]"].flags
    assert intake.uncertain_tokens_count == 4


def test_fuzzy_drug_candidates_require_confirmation(use_engines):
    use_engines(FakeEngine([[W("Tab", 0.95, 10, 10), W("Metfornin", 0.72, 80, 10, 240), W("500mg", 0.97, 250, 10, 330)]]))
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    tok = next(t for t in intake.tokens if t.text == "Metfornin")
    assert "Metfornin" in text                                      # not replaced
    assert tok.candidates and tok.candidates[0]["generic_name"].lower() == "metformin"
    assert all(c["requires_confirmation"] for c in tok.candidates)


def test_ensemble_disagreement_is_flagged_with_both_readings(use_engines):
    a = FakeEngine([[W("Tab", 0.99, 10, 10), W("Metformin", 0.98, 80, 10, 240), W("500mg", 0.97, 250, 10, 330)]], "a")
    b = FakeEngine([[W("Tab", 0.98, 12, 11), W("Metformin", 0.97, 82, 10, 241), W("800mg", 0.96, 251, 11, 331)]], "b")
    use_engines(a, b)
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    by = {t.text: t for t in intake.tokens}
    assert "engine_disagreement" in by["500mg"].flags and by["500mg"].alternatives == ["800mg"]
    assert not by["Metformin"].flags and by["Metformin"].source == "ensemble"
    assert intake.engines == ["a", "b"]


def test_multipage_tiff_keeps_page_numbers(use_engines):
    use_engines(FakeEngine([RX_LINE, DX_LINE]))
    frames = [Image.new("RGB", (400, 200), "white"), Image.new("RGB", (400, 200), "white")]
    buf = io.BytesIO()
    frames[0].save(buf, "TIFF", save_all=True, append_images=frames[1:])
    data = buf.getvalue()
    assert sniff_file_type(data) == "tiff"
    text, intake, _ = DocumentProcessor().extract_with_crops(data, "tiff", "rx.tiff")
    assert intake.pages == 2
    assert {t.page for t in intake.tokens} == {1, 2}
    assert "Metformin" in text and "diabetes" in text


def test_scanned_pdf_without_text_layer_is_rasterised_and_ocred(use_engines):
    fake = FakeEngine([RX_LINE])
    use_engines(fake)
    buf = io.BytesIO()
    Image.new("RGB", (600, 400), "white").save(buf, "PDF")
    text, intake, _ = DocumentProcessor().extract_with_crops(buf.getvalue(), "pdf", "scan.pdf")
    assert fake.calls == 1 and "Metformin 500mg" in text and intake.source == "ocr"


def test_crops_for_flagged_tokens(use_engines):
    use_engines(FakeEngine([[W("Tab", 0.99, 10, 10), W("Metformin", 0.60, 80, 10, 240, 40)]]))
    _, intake, crops = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    tok = next(t for t in intake.tokens if t.text == "Metformin")
    assert tok.crop_id in crops
    crop = Image.open(io.BytesIO(crops[tok.crop_id]))
    assert crop.size[0] >= 160 and crop.size[1] >= 30
    assert next(t for t in intake.tokens if t.text == "Tab").crop_id is None


def test_no_engine_is_explicit(use_engines):
    use_engines()
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    assert text == "" and intake.ocr_status == "ocr_unavailable" and intake.mean_confidence is None


def test_engine_with_no_text_is_explicit(use_engines):
    use_engines(FakeEngine([[]]))
    text, intake, _ = DocumentProcessor().extract_with_crops(png(), "png", "rx.png")
    assert text == "" and intake.ocr_status == "ocr_no_text"


# ------------------------------------------------------------------ integration: API + pipeline
def test_uploaded_scan_with_flagged_tokens_is_held_and_crops_served(use_engines):
    words = [W("Diagnosis:", 0.99, 10, 10, 150), W("Essential", 0.98, 160, 10, 280), W("hypertension", 0.98, 290, 10, 450),
             W("Tab", 0.99, 10, 60), W("Amlodipine", 0.99, 80, 60, 240), W("5mg", 0.84, 250, 60, 300), W("OD", 0.99, 310, 60, 350)]
    use_engines(FakeEngine([words]))
    c = auth_client()
    img = png(text_lines=["unique scan"])
    r = c.post("/v1/documents/upload", files={"file": ("scan.png", img, "image/png")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["overall_status"] == "hold_verify_prescriber"
    assert any(x.startswith("ocr_uncertain_tokens:") for x in body["result"]["routing_reasons"])
    med = body["result"]["medications"][0]
    assert med["evidence"][0]["bbox"] and med["evidence"][0]["page"] == 1   # evidence linked to the image

    did = body["document_id"]
    ocr = c.get(f"/v1/documents/{did}/ocr").json()
    flagged = [t for t in ocr["tokens"] if t["flags"]]
    assert [t["text"] for t in flagged] == ["5mg"] and flagged[0]["crop_id"]
    crop = c.get(f"/v1/documents/{did}/ocr/crops/{flagged[0]['crop_id']}")
    assert crop.status_code == 200 and crop.headers["content-type"] == "image/png"

    other = auth_client(("coder",), username="ocr-other", tenant="tenant_ocr")
    assert other.get(f"/v1/documents/{did}/ocr").status_code == 404
    assert other.get(f"/v1/documents/{did}/ocr/crops/{flagged[0]['crop_id']}").status_code == 404
    assert c.get(f"/v1/documents/{did}/ocr/crops/{'0' * 64}").status_code == 404


def test_upload_digital_pdf_runs_pipeline(use_engines):
    use_engines()
    c = auth_client()
    r = c.post("/v1/documents/upload", files={"file": ("rx.pdf", text_pdf(["Diagnosis: Essential hypertension",
                                                                           "Tab Amlodipine 5mg OD", "Ref E1-pdf"]),
                                                       "application/pdf")})
    assert r.status_code == 200, r.text
    assert any(d["documented_text"].lower().startswith("essential hypertension") for d in r.json()["result"]["diagnoses"])


# ------------------------------------------------------------------ real engine smoke test
@pytest.mark.skipif(not ocr_engines.RapidOCREngine().available(), reason="rapidocr not installed")
def test_rapidocr_reads_clean_printed_text():
    ocr_engines.override_engines(None)
    text, intake, _ = DocumentProcessor(engines=[ocr_engines.RapidOCREngine()]).extract_with_crops(
        png(text_lines=["Tab Metformin 500mg BD"]), "png", "rx.png")
    assert "Metformin" in text and "500mg" in text
    assert intake.mean_confidence and intake.mean_confidence > 0.9


@pytest.mark.skipif(not ocr_engines.RapidOCREngine().available(), reason="rapidocr not installed")
def test_rapidocr_blank_page_is_no_text_not_a_crash():
    text, intake, _ = DocumentProcessor(engines=[ocr_engines.RapidOCREngine()]).extract_with_crops(
        png(), "png", "blank.png")
    assert text == "" and intake.ocr_status == "ocr_no_text"


# ------------------------------------------------------------------ layout + upscaling (real-form feedback)
class SizeRecordingEngine(FakeEngine):
    def recognize(self, image):
        self.seen = image.size
        return super().recognize(image)


def L(text, conf, x0, y0, x1, y1, line):
    return OCRWord(text=text, confidence=conf, bbox=[x0, y0, x1, y1], line=line)


def test_two_column_form_is_read_column_by_column(use_engines):
    # Left column: "Examination:" + two handwritten lines; right column: "Provisional Diagnosis:" + two lines.
    words = [L("Examination:", 0.99, 10, 100, 150, 120, 0), L("Provisional", 0.99, 420, 100, 520, 120, 1),
             L("Diagnosis:", 0.99, 525, 100, 620, 120, 1),
             L("Bowel", 0.95, 20, 130, 90, 155, 2), L("normal", 0.95, 100, 130, 180, 155, 2),
             L("Acute", 0.95, 430, 135, 500, 160, 3), L("appendicitis", 0.95, 505, 135, 640, 160, 3),
             L("Tenderness", 0.95, 20, 170, 150, 195, 4), L("in", 0.95, 155, 170, 175, 195, 4), L("RIF", 0.95, 180, 170, 230, 195, 4),
             L("query", 0.95, 430, 175, 500, 200, 5)]
    use_engines(FakeEngine([words]))
    text, intake, _ = DocumentProcessor().extract_with_crops(png(size=(700, 260)), "png", "form.png")
    lines = text.splitlines()
    assert lines[:3] == ["Examination:", "Bowel normal", "Tenderness in RIF"]
    assert lines[3:] == ["Provisional Diagnosis:", "Acute appendicitis", "query"]
    for t in intake.tokens:
        assert text[t.start:t.end] == t.text


def test_words_split_into_several_boxes_on_one_row_stay_one_line(use_engines):
    words = [L("Pain", 0.95, 10, 10, 60, 30, 0), L("in", 0.95, 65, 10, 80, 30, 0), L("RIF", 0.95, 120, 12, 160, 32, 1),
             L("3", 0.95, 200, 11, 215, 31, 2), L("days", 0.95, 220, 11, 270, 31, 2)]
    use_engines(FakeEngine([words]))
    text, _, _ = DocumentProcessor().extract_with_crops(png(size=(400, 60)), "png", "row.png")
    assert text == "Pain in RIF 3 days"


def test_small_photos_are_upscaled_and_boxes_mapped_back():
    """The RapidOCR adapter OCRs an upscaled copy of small photos and returns original-pixel boxes."""
    seen = {}

    class Probe(ocr_engines.RapidOCREngine):
        def _raw(self, image):
            seen["size"] = image.size
            return [OCRWord(text="Metformin", confidence=0.9, bbox=[140, 20, 480, 80], line=0)]

    words = Probe().recognize(Image.new("RGB", (800, 300), "white"))
    assert seen["size"][0] >= 1600
    assert words[0].bbox == pytest.approx([140 / 2, 20 / 2, 480 / 2, 80 / 2], abs=1)
    big = {}

    class Probe2(Probe):
        def _raw(self, image):
            big["size"] = image.size
            return []
    Probe2().recognize(Image.new("RGB", (2400, 3000), "white"))
    assert big["size"] == (2400, 3000)                                  # large scans are not upscaled


def test_form_columns_anchored_on_printed_section_labels(use_engines):
    """Handwriting crosses the printed column divider, so there is no whitespace gap; the printed
    labels on one row define the columns and each line belongs to the column where it starts."""
    ln = iter(range(100))
    def line(text, x0, y0, x1, conf=0.95):
        i = next(ln)
        parts, out, x = text.split(), [], x0
        step = (x1 - x0) / max(1, len(parts))
        for p in parts:
            out.append(L(p, conf, x, y0, x + step - 4, y0 + 25, i))
            x += step
        return out
    words = (line("Hospital Name", 10, 5, 300) +
             line("Examination:", 10, 100, 140) + line("Provisional Diagnosis:", 380, 100, 560) +
             line("Bowel + Bladder -> Normal", 20, 128, 470) + line("T +", 640, 120, 690) +
             line("Tenderness in RIF", 20, 165, 330) + line("R +", 640, 160, 690) +
             line("Treatment:", 10, 220, 120) + line("Investigation:", 380, 220, 510) +
             line("Inj Omeprazole 40mg IV", 20, 250, 360) + line("CXR", 450, 252, 500) +
             line("ECG", 450, 290, 500))
    use_engines(FakeEngine([words]))
    text, intake, _ = DocumentProcessor().extract_with_crops(png(size=(720, 340)), "png", "form.png")
    assert text.splitlines() == ["Hospital Name",
                                 "Examination:", "Bowel + Bladder -> Normal", "Tenderness in RIF",
                                 "Provisional Diagnosis:", "T +", "R +",
                                 "Treatment:", "Inj Omeprazole 40mg IV",
                                 "Investigation:", "CXR", "ECG"]
    for t in intake.tokens:
        assert text[t.start:t.end] == t.text


def test_ocr_tolerant_section_headers():
    from src.nlp.preprocessor import TextPreprocessor
    secs = {c.strip(): s for s, _, _, c in TextPreprocessor().segment_lines(
        "Presenting Complalnts:\nPain in RIF\nExamination:\nTenderness in RIF\nTreatment:\nInj Omeprazole 40mg IV\n")}
    assert secs["Pain in RIF"] == "CHIEF_COMPLAINT"
    assert secs["Tenderness in RIF"] == "EXAMINATION"
    assert secs["Inj Omeprazole 40mg IV"] == "MEDICATIONS"
