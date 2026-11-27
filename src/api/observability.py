"""
Metrics and structured logging (D4). No PHI: logs and metrics carry route templates
(e.g. /v1/documents/{doc_id}/result), status codes, durations and counts only - never
request bodies, query strings, document text, names or document ids.
"""

import json
import logging
import sys
import threading
import time
import uuid
from collections import defaultdict
from typing import Dict, Tuple

BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30, 45, 60)

_log = logging.getLogger("clinical_agent")
if not _log.handlers:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(h)
    _log.setLevel(logging.INFO)
    _log.propagate = False


def log_event(event: str, **fields):
    _log.info(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event, **fields}))


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.counters: Dict[Tuple[str, Tuple], float] = defaultdict(float)
        self.hist: Dict[Tuple[str, Tuple], list] = {}

    def inc(self, name: str, value: float = 1.0, **labels):
        with self._lock:
            self.counters[(name, tuple(sorted(labels.items())))] += value

    def observe(self, name: str, value: float, **labels):
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            h = self.hist.setdefault(key, [0] * len(BUCKETS) + [0, 0.0])  # buckets..., count, sum
            for i, b in enumerate(BUCKETS):
                if value <= b:
                    h[i] += 1
            h[-2] += 1
            h[-1] += value

    @staticmethod
    def _labels(lbl: Tuple, extra: str = "") -> str:
        parts = [f'{k}="{v}"' for k, v in lbl] + ([extra] if extra else [])
        return "{" + ",".join(parts) + "}" if parts else ""

    def render(self, gauges: Dict[str, float] = None) -> str:
        lines = []
        with self._lock:
            for (name, lbl), v in sorted(self.counters.items()):
                lines.append(f"{name}{self._labels(lbl)} {v}")
            for (name, lbl), h in sorted(self.hist.items()):
                for i, b in enumerate(BUCKETS):
                    lines.append(f"{name}_bucket{self._labels(lbl, f'le=\"{b}\"')} {h[i]}")
                lines.append(f"{name}_bucket{self._labels(lbl, 'le=\"+Inf\"')} {h[-2]}")
                lines.append(f"{name}_count{self._labels(lbl)} {h[-2]}")
                lines.append(f"{name}_sum{self._labels(lbl)} {round(h[-1], 6)}")
        for k, v in (gauges or {}).items():
            lines.append(f"{k} {v}")
        return "\n".join(lines) + "\n"


METRICS = Metrics()


async def observability_middleware(request, call_next):
    start = time.perf_counter()
    rid = uuid.uuid4().hex[:12]
    status = 500
    request.state.request_id = rid
    try:
        try:
            response = await call_next(request)
        except Exception as exc:  # V7: generic body, no exception text (may contain PHI), class name logged only
            from fastapi.responses import JSONResponse
            log_event("unhandled_error", request_id=rid, error=type(exc).__name__)
            response = JSONResponse({"detail": "Internal server error", "request_id": rid}, status_code=500)
        status = response.status_code
        response.headers["X-Request-ID"] = rid
        return response
    finally:
        route = request.scope.get("route")
        template = getattr(route, "path", "unmatched")
        dur = time.perf_counter() - start
        METRICS.inc("http_requests_total", method=request.method, route=template, status=str(status))
        METRICS.observe("http_request_duration_seconds", dur, route=template)
        log_event("http_request", request_id=rid, method=request.method, route=template, status=status,
                  duration_ms=round(dur * 1000, 1))
