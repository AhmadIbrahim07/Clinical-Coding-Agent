"""
CVE-2026-137940 (Pillow <= 13.0.0): ImageMath integer division can crash the process on a crafted image. No fixed
Pillow exists yet, so CI ignores this one id. That is only acceptable while nothing on the upload / OCR path loads
PIL.ImageMath. If this test fails, remove the exception from .github/workflows/ci.yml (RB-63).

Runs in a new process: another test, or an earlier import, must not be able to hide or cause the result.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.ocr.engines import RapidOCREngine

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r'''
import io, sys
from PIL import Image
from tests.helpers import auth_client
from tests.test_phase_e_ocr import png

LINES = ["Diagnosis: Essential hypertension", "Tab Amlodipine 5mg OD"]
VULNERABLE = ("PIL.ImageMath", "PIL._imagingmath")

def convert(data, fmt, **kw):
    buf = io.BytesIO()
    Image.open(io.BytesIO(data)).convert("RGB").save(buf, fmt, **kw)
    return buf.getvalue()

page = png((1000, 300), LINES)
second = Image.open(io.BytesIO(png((1000, 300), LINES[::-1]))).convert("RGB")
# signed 32-bit greyscale TIFF: the image mode named in the advisory
signed = io.BytesIO()
Image.open(io.BytesIO(page)).convert("L").convert("I").save(signed, "TIFF")
uploads = {
    "scan.png": page,
    "scan.jpg": convert(page, "JPEG"),
    "scan.tiff": convert(page, "TIFF", save_all=True, append_images=[second]),
    "signed.tiff": signed.getvalue(),
    "scan.pdf": convert(page, "PDF", resolution=100.0),
}
client = auth_client()
for name, data in uploads.items():
    r = client.post("/v1/documents/upload", files={"file": (name, data, "application/octet-stream")})
    # signed.tiff may be read or refused; every other file must really have gone through OCR
    if name != "signed.tiff":
        assert r.status_code == 200, (name, r.status_code, r.text[:300])
        meta = r.json()["intake_metadata"]
        assert meta["source"] == "ocr" and meta["engines"], (name, meta)
    else:
        assert r.status_code in (200, 422), (name, r.status_code, r.text[:300])
    loaded = [m for m in VULNERABLE if m in sys.modules]
    assert not loaded, f"{name}: {loaded} imported on the upload path"
    print("checked", name, r.status_code)

# the check itself works: importing the module is seen
import PIL.ImageMath
assert all(m in sys.modules for m in VULNERABLE)
print("ALL_CHECKED")
'''


@pytest.mark.skipif(not RapidOCREngine().available(), reason="rapidocr not installed")
def test_upload_and_ocr_never_import_imagemath(tmp_path):
    env = {**os.environ, "CLINICAL_AGENT_ENVIRONMENT": "test", "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8",
           "CLINICAL_AGENT_RUNTIME_DIR": str(tmp_path / "runtime"), "CLINICAL_AGENT_AUDIT_LOG_DIR": str(tmp_path / "audit")}
    for name in ("CLINICAL_AGENT_DATABASE_URL", "CLINICAL_AGENT_AUDIT_BACKEND"):      # own SQLite file, also in the PostgreSQL job
        env.pop(name, None)
    r = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True,
                       encoding="utf-8", timeout=600)
    assert r.returncode == 0 and "ALL_CHECKED" in r.stdout, r.stdout[-1500:] + r.stderr[-3000:]
    print(r.stdout)
