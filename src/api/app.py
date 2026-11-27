"""
FastAPI Application Entry Point
Complies with FSD §2, §6 and BRD §8.5.

Phase D: explicit CORS origins (no wildcard, no credentials - tokens travel in the
Authorization header), in-process queue worker (optional), /metrics (no PHI), structured
request logs (no PHI), security headers on every response.
"""

import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from src.api import demo
from src.api.observability import METRICS, log_event, observability_middleware
from src.api.knowledge_routes import router as knowledge_router
from src.api.routes import cds_router, documents, router
from src.config import DEMO_BANNER, settings
from src.storage.db import Job, get_engine, session
from src.storage.documents import Worker
from src.terminology.loader import get_icd_catalog, get_rxnorm_catalog

_worker = None
_anchor_stop = threading.Event()
_demo_stop = threading.Event()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _worker
    get_engine()
    if settings.ENVIRONMENT == "production":           # Phase I: reviewed KB needs a reviewer and covered drugs
        from src.knowledge import runtime as kb_runtime
        kb_runtime.check_ready_for_production()
    if settings.WORKER_IN_PROCESS and settings.PROCESSING_MODE == "async":
        _worker = Worker(documents)
        _worker.start()
    from src.audit import anchor
    _anchor_stop.clear()
    anchor.start_scheduler(_anchor_stop)               # H3: no-op unless an anchor destination is set
    if settings.DEMO_MODE:                             # public demo: delete data older than 24 h, hourly
        _demo_stop.clear()
        demo.start_cleanup_scheduler(_demo_stop)
        log_event("demo_mode", retention_hours=settings.DEMO_RETENTION_HOURS,
                  rate_limit_per_minute=settings.DEMO_RATE_LIMIT_PER_MINUTE)
    log_event("startup", environment=settings.ENVIRONMENT, auth_enabled=settings.AUTH_ENABLED,
              processing_mode=settings.PROCESSING_MODE, database=settings.DATABASE_URL.split(":")[0])
    yield
    _anchor_stop.set()
    _demo_stop.set()
    if _worker:
        _worker.stop()


app = FastAPI(
    title="AI Clinical Coding & Medication Intelligence Agent",
    description="Clinical decision support for ICD coding, medication normalization, safety checking and FHIR R4 output. "
                "All outputs require human review." + (f" {DEMO_BANNER}" if settings.DEMO_MODE else ""),
    version=settings.VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Authorization", "Content-Type"],
)
app.middleware("http")(demo.demo_middleware)       # pass-through unless DEMO_MODE; inside observability
app.middleware("http")(observability_middleware)


@app.middleware("http")
async def body_size_limit(request, call_next):
    """Rejects oversized bodies by Content-Length before they are read (uploads have their own cap)."""
    from fastapi.responses import JSONResponse
    limit_mb = settings.MAX_UPLOAD_MB + 1 if request.url.path == "/v1/documents/upload" else settings.MAX_JSON_BODY_MB
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit_mb * 1024 * 1024:
        return JSONResponse({"detail": f"Request body exceeds {limit_mb} MB."}, status_code=413)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
    if request.url.path.startswith("/v1/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(router)
app.include_router(cds_router)
app.include_router(knowledge_router)

frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
if frontend_dir.exists():
    app.mount("/ui", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/ui/")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/health")
def health_check():
    out = {
        "status": "healthy",
        "service": settings.APP_NAME,
        "version": settings.VERSION,
        "pipeline_version": settings.PIPELINE_VERSION,
        "environment": settings.ENVIRONMENT,
        "icd_version": get_icd_catalog().current.label,
        "icd_editions": [f"{e['code_system']} {e['edition']}" for e in get_icd_catalog().describe()["editions"]],
        "rxnorm_version": get_rxnorm_catalog().version_label,
        "rules_version": settings.RULES_VERSION,
        "processing_mode": settings.PROCESSING_MODE,
    }
    if settings.DEMO_MODE:                              # the UI shows the banner and guest sign-in
        out["demo_mode"] = True
    return out


@app.get("/metrics", include_in_schema=False)
def metrics():
    if not settings.METRICS_PUBLIC:
        return Response(status_code=404)
    with session() as s:
        depth = dict(s.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    gauges = {f'queue_jobs{{status="{k}"}}': v for k, v in depth.items()}
    return PlainTextResponse(METRICS.render(gauges), media_type="text/plain; version=0.0.4")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("src.api.app:app", host="127.0.0.1", port=8000, reload=settings.ENVIRONMENT == "development")
