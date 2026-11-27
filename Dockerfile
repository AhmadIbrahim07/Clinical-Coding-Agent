# Clinical Coding & Medication Intelligence Agent - API + reviewer UI (Phase F10).
# Build after the terminology stores exist (python -m src.terminology.ingest...; see README):
#   docker build -t clinical-agent .
# Runtime data (database, raw-document store, audit chain) lives on the /app/var volume.
FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libgomp: onnxruntime / opencv; libgl not needed (opencv-python-headless)
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && python -m spacy download en_core_web_sm

COPY src/ src/
COPY frontend/ frontend/
COPY data/ data/
COPY run.py .

# Unprivileged user; only the runtime volume is writable.
RUN useradd --system --uid 10001 --home /app appuser \
 && mkdir -p /app/var \
 && chown -R appuser /app/var
USER appuser

ENV CLINICAL_AGENT_ENVIRONMENT=production \
    CLINICAL_AGENT_RUNTIME_DIR=/app/var/runtime \
    CLINICAL_AGENT_AUDIT_LOG_DIR=/app/var/audit_logs \
    CLINICAL_AGENT_MALWARE_SCANNER=clamd
# Required at run time (never baked into the image): CLINICAL_AGENT_JWT_SECRET,
# CLINICAL_AGENT_CLAMD_HOST, and CLINICAL_AGENT_CORS_ALLOWED_ORIGINS. TLS terminates at the proxy.

VOLUME ["/app/var"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# No auto-reloader in the image; one worker process per container (scale with replicas).
CMD ["uvicorn", "src.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
