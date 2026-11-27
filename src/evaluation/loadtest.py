"""
Load / latency test against the BO-6 P95 targets (E3): 15 s for digital text, 45 s for scanned.

    # in-process (no server; synthetic principal in an isolated tenant, nothing persisted for users)
    python -m src.evaluation.loadtest --text 50 --scanned 10 --concurrency 4
    # against a running server (token of a dedicated service/clinical account)
    python -m src.evaluation.loadtest --base-url http://127.0.0.1:8000 --token $TOKEN --text 50

Documents are synthetic and unique per request (no idempotency short-cut). The scanned set is
rendered PNG prescriptions, so OCR cost is included. Results are latency of the full request
(sync mode) from the client's point of view.
"""
from __future__ import annotations

import argparse
import io
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

from src.evaluation.metrics import percentile

TARGETS = {"text": 15.0, "scanned": 45.0}
TEXT_TEMPLATE = ("Date: 2026-10-24\nAge: {age} years\nAllergies: NKDA\nDiagnosis:\n1. Type 2 diabetes mellitus\n"
                 "2. Essential hypertension\nRx:\n1. Tab Metformin 500mg BD x 30d\n2. Tab Amlodipine 5mg OD\n"
                 "3. Tab Atorvastatin 20mg HS\nRef: {ref}")


def _scan_png(ref: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1100, 560), "white")
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype("arial.ttf", 30)
    except OSError:
        f = ImageFont.load_default()
    for i, line in enumerate(["Date: 2026-10-24", "Allergies: NKDA", "Diagnosis: Essential hypertension", "Rx:",
                              "Tab Amlodipine 5mg OD", f"Ref {ref}"]):
        d.text((30, 30 + 80 * i), line, fill="black", font=f)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _client(base_url: Optional[str], token: Optional[str]):
    if base_url:
        import httpx
        return httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=120), None
    from fastapi.testclient import TestClient
    from src.api.app import app
    from src.auth.service import Principal, current_principal
    tenant = f"loadtest-{uuid.uuid4().hex[:8]}"
    app.dependency_overrides[current_principal] = lambda: Principal("loadtest", ["doctor", "coder", "pharmacist"], tenant)
    return TestClient(app), lambda: app.dependency_overrides.pop(current_principal, None)


def run(n_text: int = 20, n_scanned: int = 5, concurrency: int = 4, base_url: Optional[str] = None,
        token: Optional[str] = None) -> Dict:
    client, cleanup = _client(base_url, token)
    try:
        from src.ocr.engines import get_engines
        if not base_url and not get_engines():
            n_scanned = 0                                  # no OCR engine: scanned latency not measurable here

        def one(kind: str):
            ref = uuid.uuid4().hex[:10]
            t0 = time.perf_counter()
            if kind == "text":
                r = client.post("/v1/documents", json={"text": TEXT_TEMPLATE.format(age=40 + len(ref) % 40, ref=ref)})
            else:
                r = client.post("/v1/documents/upload", files={"file": (f"{ref}.png", _scan_png(ref), "image/png")})
            return kind, time.perf_counter() - t0, r.status_code

        jobs = ["text"] * n_text + ["scanned"] * n_scanned
        if jobs:                                           # warm-up (model loading) is not counted
            one("scanned" if n_scanned else "text")
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
            results = list(ex.map(one, jobs))
    finally:
        if cleanup:
            cleanup()
    out: Dict = {"targets": TARGETS, "concurrency": concurrency, "mode": "server" if base_url else "in-process"}
    for kind in ("text", "scanned"):
        lat = [d for k, d, _ in results if k == kind]
        errs = sum(1 for k, _, s in results if k == kind and s >= 400)
        p95 = percentile(lat, 0.95)
        out[kind] = {"n": len(lat), "errors": errs, "p50_seconds": percentile(lat, 0.50), "p95_seconds": p95,
                     "max_seconds": round(max(lat), 4) if lat else None,
                     "meets_target": None if p95 is None else p95 <= TARGETS[kind]}
    return out


def main(argv: Optional[List[str]] = None):
    ap = argparse.ArgumentParser(prog="python -m src.evaluation.loadtest")
    ap.add_argument("--text", type=int, default=20)
    ap.add_argument("--scanned", type=int, default=5)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--token", default=None)
    a = ap.parse_args(argv)
    print(json.dumps(run(a.text, a.scanned, a.concurrency, a.base_url, a.token), indent=2))


if __name__ == "__main__":
    main()
