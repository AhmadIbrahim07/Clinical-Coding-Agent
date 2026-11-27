"""
Public demo mode (CLINICAL_AGENT_DEMO_MODE, default off). For a portfolio demo on synthetic data,
e.g. a free Render web service. With DEMO_MODE off, the middleware passes every request through
unchanged and the guest endpoint does not exist.

When on:
- POST /v1/auth/guest ("Continue as guest") creates a guest user with the coder role only, in its
  own demo tenant, so guests never see each other's documents. Guests have no password; sessions
  follow the normal idle and absolute timeouts.
- File upload, break-glass and every /v1/admin route (configuration, terminology reload, FHIR push
  retry, knowledge reviewers, restrictions, requeue) answer 403 to signed-in callers; without a
  token the route's normal 401 stands. FHIR push cannot be enabled (settings refuse it) and the
  push service and review route also skip it at runtime.
- Signed-in analyses (document submit / re-analyze, safety check, de-identification, CDS Hooks) are
  limited to DEMO_RATE_LIMIT_PER_MINUTE per client IP (429 with Retry-After). Notes longer than
  DEMO_MAX_NOTE_CHARS are refused in the submit route (413).
- cleanup() deletes documents (with their jobs, reviews, history and raw bytes) and guest users
  older than DEMO_RETENTION_HOURS. It runs at startup and every DEMO_CLEANUP_INTERVAL_MINUTES.
  The audit trail is append-only and is never edited; the cleanup itself is audited (counts only).

Client IP is request.client.host: behind a proxy, run uvicorn with --proxy-headers and
--forwarded-allow-ips so it is the visitor's address (Dockerfile.render does). Limits are kept in
memory, so they apply per process (the demo runs one worker).
"""
from __future__ import annotations

import math
import re
import secrets
import threading
import time
from datetime import timedelta
from typing import Callable, Dict, List, Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from starlette.concurrency import run_in_threadpool

from src.api.observability import log_event
from src.config import settings
from src.storage.db import (AuditSample, DeidMap, Document, Feedback, FhirPush, Job, ResultHistory, Review,
                            SessionRow, User, session, utcnow)

GUEST_PATH = "/v1/auth/guest"
GUEST_PREFIX = "guest-"
GUEST_ROLES = ["coder"]
GUEST_PASSWORD_HASH = "!guest-no-password"       # not a scrypt hash: password login can never match
BLOCKED_PREFIXES = ("/v1/documents/upload", "/v1/break-glass", "/v1/admin")
BLOCKED_DETAIL = "This feature is turned off in the public demo."
ANALYSIS_ROUTES = [re.compile(p) for p in (
    r"^/v1/documents/?$",
    r"^/v1/documents/[^/]+/reanalyze$",
    r"^/v1/safety/check$",
    r"^/v1/deid/mask$",
    r"^/cds-services/medication-prescribe$",
)]


# ------------------------------------------------------------------ rate limiting
class RateLimiter:
    """Sliding one-minute window per key, in memory. hit() returns None when allowed, otherwise the
    seconds until the oldest counted request leaves the window."""

    MAX_KEYS = 10000

    def __init__(self, clock: Callable[[], float] = time.monotonic, window_s: float = 60.0):
        self._clock, self._window = clock, window_s
        self._hits: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> Optional[float]:
        now = self._clock()
        with self._lock:
            recent = [t for t in self._hits.get(key, ()) if now - t < self._window]
            if len(recent) >= limit:
                self._hits[key] = recent
                return max(0.0, self._window - (now - recent[0]))
            recent.append(now)
            self._hits[key] = recent
            if len(self._hits) > self.MAX_KEYS:              # bound memory: drop keys with no recent hits
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < self._window}
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_analyses = RateLimiter()
_guest_signins = RateLimiter()


def reset_limits() -> None:
    _analyses.reset()
    _guest_signins.reset()


def is_blocked(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in BLOCKED_PREFIXES)


def is_analysis(method: str, path: str) -> bool:
    return method == "POST" and any(r.match(path) for r in ANALYSIS_ROUTES)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _too_many(wait_s: float, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=429,
                        headers={"Retry-After": str(max(1, math.ceil(wait_s)))})


# ------------------------------------------------------------------ guest sign-in
def guest_sign_in() -> Dict:
    from src.audit.logger import get_audit_logger
    from src.auth.service import issue_session
    tag = secrets.token_hex(6)
    username, tenant = f"{GUEST_PREFIX}{tag}", f"demo-{tag}"
    with session() as s:
        u = User(username=username, password_hash=GUEST_PASSWORD_HASH, roles=",".join(GUEST_ROLES), tenant_id=tenant)
        s.add(u)
        s.commit()
        tok = issue_session(s, u)
    get_audit_logger().log_event("AUTH_LOGIN", None, {"roles": tok["roles"], "tenant": tenant, "guest": True},
                                 user_id=username)
    return tok


# ------------------------------------------------------------------ middleware
async def demo_middleware(request: Request, call_next):
    if not settings.DEMO_MODE:
        return await call_next(request)
    path, method = request.url.path, request.method
    if path == GUEST_PATH and method == "POST":
        wait = _guest_signins.hit(_client_ip(request), settings.DEMO_GUEST_SIGNINS_PER_MINUTE)
        if wait is not None:
            return _too_many(wait, "Too many guest sign-ins from this address. Please wait a minute.")
        return JSONResponse(await run_in_threadpool(guest_sign_in))
    if is_blocked(path) and request.headers.get("authorization"):
        # Every blocked route requires sign-in: without a token the route's own check answers 401,
        # exactly as outside the demo. Any caller presenting a token gets 403 before the route runs.
        return JSONResponse({"detail": BLOCKED_DETAIL}, status_code=403)
    if is_analysis(method, path) and request.headers.get("authorization"):
        # Every analysis route requires sign-in, so requests without a token get the route's 401
        # (unchanged) and do not use up the address's budget.
        wait = _analyses.hit(_client_ip(request), settings.DEMO_RATE_LIMIT_PER_MINUTE)
        if wait is not None:
            return _too_many(wait, f"The public demo allows {settings.DEMO_RATE_LIMIT_PER_MINUTE} analyses per "
                                   "minute. Please wait a moment and try again.")
    return await call_next(request)


# ------------------------------------------------------------------ retention (24 h)
def cleanup() -> Dict[str, int]:
    from src.audit.logger import get_audit_logger
    from src.storage.raw_store import RawStore
    from src.storage.retention import _crops
    cutoff = utcnow() - timedelta(hours=settings.DEMO_RETENTION_HOURS)
    report = {"documents_deleted": 0, "raw_objects_deleted": 0, "guest_users_deleted": 0, "deid_maps_deleted": 0}
    objects = set()
    with session() as s:
        old = list(s.scalars(select(Document).where(Document.received_at < cutoff)))
        ids = [d.id for d in old]
        if ids:
            for d in old:
                objects.add(d.sha256)
                objects.update(_crops(d.ocr_json) if d.ocr_json else [])
            for model in (Job, Review, ResultHistory, AuditSample, FhirPush, Feedback):
                s.execute(delete(model).where(model.document_id.in_(ids)))
            s.execute(delete(Document).where(Document.id.in_(ids)))
            objects -= set(s.scalars(select(Document.sha256)))   # content-addressed: bytes still in use stay
        gids = list(s.scalars(select(User.id).where(User.username.like(f"{GUEST_PREFIX}%"),
                                                    User.password_hash == GUEST_PASSWORD_HASH,
                                                    User.created_at < cutoff)))
        if gids:
            s.execute(delete(SessionRow).where(SessionRow.user_id.in_(gids)))
            s.execute(delete(User).where(User.id.in_(gids)))
        report["deid_maps_deleted"] = s.execute(delete(DeidMap).where(DeidMap.created_at < cutoff)).rowcount or 0
        s.commit()
    store = RawStore()
    report["documents_deleted"], report["guest_users_deleted"] = len(ids), len(gids)
    report["raw_objects_deleted"] = sum(1 for sha in objects if store.delete(sha))
    if any(report.values()):
        get_audit_logger().log_event("DEMO_CLEANUP", None, {**report, "cutoff": cutoff.isoformat()},
                                     user_id="system:demo-cleanup")
    return report


def start_cleanup_scheduler(stop: threading.Event, interval_s: Optional[float] = None) -> threading.Thread:
    """Runs cleanup() now and then every DEMO_CLEANUP_INTERVAL_MINUTES until `stop` is set."""
    interval = interval_s if interval_s is not None else settings.DEMO_CLEANUP_INTERVAL_MINUTES * 60

    def run():
        while True:
            try:
                report = cleanup()
                if any(report.values()):
                    log_event("demo_cleanup", **report)
            except Exception as e:                       # never take the server down; counts only, no PHI
                log_event("demo_cleanup_failed", error=type(e).__name__)
            if stop.wait(interval):
                return

    t = threading.Thread(target=run, name="demo-cleanup", daemon=True)
    t.start()
    return t
