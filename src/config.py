"""
System Configuration for AI Clinical Coding & Medication Intelligence Agent
Complies with BRD v1.0 and FSD v1.0 specifications.

Every setting can be overridden with an environment variable prefixed CLINICAL_AGENT_
(e.g. CLINICAL_AGENT_DATABASE_URL). Paths left unset are derived from BASE_DIR, so setting
CLINICAL_AGENT_BASE_DIR relocates all data directories consistently (D5).
Terminology versions are read from the loaded data (see /health), not from settings.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_BASE = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CLINICAL_AGENT_", extra="ignore")

    # ------------------------------------------------------------------ metadata
    APP_NAME: str = "AI Clinical Coding & Medication Intelligence Agent"
    VERSION: str = "1.0.0"
    PIPELINE_VERSION: str = "1.0.0"
    RULES_VERSION: str = "2026.11"
    RXNORM_VERSION: str = "stub-2026-04"  # label for the JSON stub catalog only
    ENVIRONMENT: str = "development"       # development | test | production

    # ------------------------------------------------------------------ paths (derived from BASE_DIR)
    BASE_DIR: Path = _DEFAULT_BASE
    DATA_DIR: Optional[Path] = None
    TERMINOLOGY_DIR: Optional[Path] = None
    SAFETY_DIR: Optional[Path] = None
    GUIDELINE_DIR: Optional[Path] = None
    KNOWLEDGE_DIR: Optional[Path] = None
    BUILD_DIR: Optional[Path] = None          # built terminology stores + manifest.json (not committed)
    RUNTIME_DIR: Optional[Path] = None        # SQLite DB, raw document store, secrets (not committed)
    RAW_STORE_DIR: Optional[Path] = None      # write-once content-addressed raw documents (D1)
    AUDIT_LOG_DIR: Optional[Path] = None
    AUDIT_BACKEND: Literal["file", "database"] = "file"   # G7: database for multi-host (PostgreSQL)
    CALIBRATION_PATH: Optional[Path] = None   # C5: fitted calibrator; None = raw confidence (RB-45)
    # H3: the audit chain head (hashes only, no PHI) is exported to a system the database
    # administrator does not control, so a wholesale rewrite of the chain is detectable.
    AUDIT_ANCHOR_FILE: Optional[Path] = None           # append-only JSONL, e.g. on a WORM share / other host
    AUDIT_ANCHOR_WEBHOOK_URL: Optional[str] = None     # internal anchoring / SIEM endpoint
    AUDIT_ANCHOR_INTERVAL_MINUTES: int = 60

    # ------------------------------------------------------------------ persistence / queue (D1)
    DATABASE_URL: Optional[str] = None        # default sqlite:///<RUNTIME_DIR>/app.db; postgresql+psycopg://... supported
    # H1: production PostgreSQL connections must verify the server certificate (sslmode=verify-full
    # or verify-ca). Set false only when the database is on the same host / a private container network.
    DATABASE_REQUIRE_TLS: bool = True
    PROCESSING_MODE: str = "sync"             # sync: process in the request; async: queue + worker, poll /status
    WORKER_IN_PROCESS: bool = True            # start a background worker thread inside the API process
    WORKER_POLL_SECONDS: float = 0.5
    JOB_MAX_ATTEMPTS: int = 3                 # then the job goes to the dead-letter queue
    JOB_RETRY_BACKOFF_SECONDS: float = 2.0
    MAX_UPLOAD_MB: int = 25                   # FR-102
    # Upload malware scanning (F5, FR-102). "clamd" streams each upload to a ClamAV daemon; production
    # refuses to start with "none". An unreachable scanner fails closed (HTTP 503).
    MALWARE_SCANNER: Literal["none", "clamd"] = "none"
    CLAMD_HOST: str = "127.0.0.1"
    CLAMD_PORT: int = 3310
    CLAMD_TIMEOUT_SECONDS: float = 30.0
    MAX_JSON_BODY_MB: int = 5                  # JSON request bodies (documents are text; uploads use MAX_UPLOAD_MB)
    # RB-55: longest document text the pipeline analyses. Longer text is refused with a clear message (HTTP
    # 413 for pasted text; status text_too_long for text from an upload), never split: splitting would cut
    # headings, duplicate and contradiction checks across the parts. Twice the longest robustness note.
    MAX_DOCUMENT_CHARS: int = 200_000
    # RB-56: wall-clock seconds one document may spend on ICD candidate retrieval. When it runs out, the
    # mentions not yet searched are left uncoded and flagged (never guessed) and the note goes to review.
    # Medications, allergies and safety checks are never cut. None = no budget.
    ICD_CODING_TIME_BUDGET_S: Optional[float] = 60.0
    # ADR 0007 (D1): a lab value written without a unit is used, visibly flagged, when only one unit is physiologically
    # plausible (Hb 12.5 -> g/dL). False: such a value is flagged and never used.
    LAB_UNIT_INFERENCE: bool = True

    # ------------------------------------------------------------------ retention (days; 0 = keep)
    RETENTION_RAW_DOCUMENT_DAYS: int = 0
    RETENTION_RESULT_DAYS: int = 0
    RETENTION_AUDIT_DAYS: int = 0             # audit is append-only; retention is enforced by archiving, never editing

    # ------------------------------------------------------------------ security (D2)
    AUTH_ENABLED: bool = True
    JWT_SECRET: Optional[str] = None          # required in production; dev/test generate one in RUNTIME_DIR
    JWT_ALGORITHM: str = "HS256"
    SESSION_ABSOLUTE_TIMEOUT_MINUTES: int = 480
    SESSION_IDLE_TIMEOUT_MINUTES: int = 30
    MFA_REQUIRED_ROLES: List[str] = ["admin"]
    CORS_ALLOWED_ORIGINS: List[str] = ["http://127.0.0.1:8000", "http://localhost:8000"]
    METRICS_PUBLIC: bool = True               # /metrics exposes no PHI (counts and latencies only)

    # ------------------------------------------------------------------ terminology (Phase B)
    TERMINOLOGY_BACKEND: str = "auto"         # auto | store | stub
    JURISDICTION_CODE_SYSTEMS: Dict[str, str] = {"US": "ICD-10-CM", "WHO": "ICD-10"}
    ICD_MIN_CANDIDATE_SCORE: float = 0.60
    ICD_MAX_CANDIDATES: int = 5
    ICD_MIN_ALTERNATIVE_SCORE: float = 0.80   # alternatives (rank 2+) below this are not shown
    # Embedding retrieval channel (docs/adr/0001, 0002). Off by default; when on but the index or model
    # is missing, retrieval reports why and falls back to the lexical channels.
    ICD_EMBEDDINGS_ENABLED: bool = False
    ICD_EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    ICD_EMBEDDING_DIM: int = 384
    ICD_EMBEDDING_FASTEMBED_VERSION: str = "0.9.1"      # same pin as requirements.txt
    ICD_EMBEDDING_CACHE_DIR: Optional[Path] = None      # default: BUILD_DIR / "models" (gitignored)
    ICD_EMBEDDING_EDITIONS: List[str] = ["FY2027"]      # editions the ingest step builds by default
    # bge-small-en-v1.5 query instruction: added to queries only, never to the indexed code texts
    ICD_EMBEDDING_QUERY_PREFIX: str = "Represent this sentence for searching relevant passages: "
    # Embedding-only score from the per-query margin z = (cos - mean(top-W)) / std(top-W) (ADR 0002).
    # z >= MIN_Z passes the 0.60 cut-off; z >= FULL_Z reaches the 0.85 cap. Tuned on synthetic_dev only.
    ICD_EMBEDDING_MARGIN_WINDOW: int = 20
    ICD_EMBEDDING_MIN_Z: float = 4.0
    ICD_EMBEDDING_FULL_Z: float = 5.5
    # Cross-encoder reranker (docs/adr/0003): REJECTED for now - no setting passed the dev guard (MiniLM
    # drops misspelling top-1; bge-reranker-base 33 s/doc). Off; model/threshold below are placeholders.
    ICD_RERANKER_ENABLED: bool = False
    ICD_RERANKER_MODEL: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    ICD_RERANKER_MIN_SCORE: float = 0.5        # embedding-only codes: calibrated rerank score that maps to 0.60
    ICD_RERANKER_POOL: int = 20                # lexical top-N (+ embedding top-N) the reranker sees
    ICD_RERANKER_PIN_LEXICAL: float = 0.90     # a lexical top-1 at or above this keeps rank 1 (user decision)
    ICD_RERANKER_DOC_TEXT: Literal["enriched", "title"] = "enriched"
    ICD_RERANKER_CACHE_PATH: Optional[Path] = None   # tuning/eval only (synthetic text); refused in production
    RXNAV_LIVE_ENABLED: bool = False

    # ------------------------------------------------------------------ knowledge base class (G3, client decision 2026-11-25)
    # development: open sources, every result says "not for clinical use".
    # licensed: the licensed product the client chooses.
    # pharmacist_reviewed (client decision 2026-11-26): free US sources where only rules a named,
    # registered US-licensed pharmacist approved are used (src/knowledge/); uncovered drugs are flagged.
    KNOWLEDGE_BASE_CLASS: Literal["development", "licensed", "pharmacist_reviewed"] = "development"
    KNOWLEDGE_BASE_NAME: Optional[str] = None     # e.g. "Lexicomp 2027-01" or "CDS reviewed KB 2026.12"; required in production
    OPENFDA_API_KEY: Optional[str] = None         # optional: higher openFDA rate limit for the knowledge importer

    # ------------------------------------------------------------------ FHIR R4 REST push (G4)
    # Approved results only (BR-030). The FHIR server is the hospital's system of record.
    FHIR_PUSH_ENABLED: bool = False
    FHIR_PUSH_BASE_URL: Optional[str] = None            # e.g. https://ehr.example.org/fhir/R4
    FHIR_PUSH_AUTH: Literal["none", "bearer", "client_credentials"] = "none"
    FHIR_PUSH_TOKEN: Optional[str] = None               # bearer
    FHIR_PUSH_TOKEN_URL: Optional[str] = None           # client_credentials (OAuth2)
    FHIR_PUSH_CLIENT_ID: Optional[str] = None
    FHIR_PUSH_CLIENT_SECRET: Optional[str] = None
    FHIR_PUSH_SCOPE: Optional[str] = None
    FHIR_PUSH_TIMEOUT_SECONDS: float = 30.0
    FHIR_PUSH_MAX_ATTEMPTS: int = 5
    FHIR_PUSH_BACKOFF_SECONDS: float = 60.0             # doubles per attempt
    # Identifier system of the EHR's MRN; lets a non-FHIR patient ref become Patient?identifier=<system>|<mrn>
    FHIR_PATIENT_IDENTIFIER_SYSTEM: Optional[str] = None
    FHIR_ENCOUNTER_IDENTIFIER_SYSTEM: Optional[str] = None

    # ------------------------------------------------------------------ break-glass (G5)
    BREAK_GLASS_ROLES: List[str] = ["doctor", "pharmacist"]
    BREAK_GLASS_MINUTES: int = 60
    BREAK_GLASS_MIN_JUSTIFICATION: int = 20
    COMPLIANCE_WEBHOOK_URL: Optional[str] = None       # internal compliance system; receives no PHI

    # ------------------------------------------------------------------ external APIs (G1, client decision 2026-11-25)
    # "No external AI on PHI; external APIs only on synthetic data, behind a flag, default off."
    # Master switch for every outbound call that can carry document-derived content (vision LLM,
    # live RxNav, non-self-hosted LLMs). Even when true, only tenants with data_class="synthetic"
    # may use them (src/security/external_policy.py). Refused in production.
    EXTERNAL_APIS_ENABLED: bool = False

    # ------------------------------------------------------------------ LLM (Phase C; self-hosted only, G2)
    LLM_PROVIDER: str = "disabled"            # disabled | fake (tests) | self_hosted | groq (synthetic tenants only)
    # Self-hosted model server (vLLM / Ollama / llama.cpp / TGI, OpenAI-compatible API), e.g.
    # http://llm:8000/v1 with model "Qwen/Qwen2.5-7B-Instruct". Must resolve to a private address.
    LLM_SELF_HOSTED_URL: Optional[str] = None
    LLM_SELF_HOSTED_MODEL: Optional[str] = None
    LLM_SELF_HOSTED_API_KEY: Optional[str] = None
    LLM_SELF_HOSTED_TIMEOUT_SECONDS: float = 120.0
    LLM_EXTRACTION_ENSEMBLE: bool = False
    LLM_CODE_SELECTOR: bool = False
    LLM_SELF_CONSISTENCY_N: int = 3
    LLM_SELECTOR_TEMPERATURE: float = 0.5     # >0 so the n samples can disagree (user decision 2026-12-05)
    # LLM query rewrite (src/coding/llm_rewrite.py): weak mentions -> standard clinical terms -> normal retrieval
    LLM_QUERY_REWRITE: bool = False
    # Grounded explanations (src/coding/explain.py, docs/adr/0005): cited, validated; never change codes.
    # Same gating as the rewrite/selector (synthetic tenants, never production).
    LLM_EXPLANATIONS: bool = False
    # OCG guideline evidence (src/knowledge/citations.py, docs/adr/0005): display only, verified mappings.
    OCG_GUIDELINE_EVIDENCE: bool = False
    # Groq (OpenAI-compatible; docs/adr/0004). External API: allowed ONLY for data_class "synthetic" tenants,
    # with EXTERNAL_APIS_ENABLED, never in production. Key from GROQ_API_KEY (environment or .env), never logged.
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    GROQ_REASONING_EFFORT: Optional[str] = "low"      # gpt-oss models: limits hidden reasoning tokens
    GROQ_TIMEOUT_SECONDS: float = 60.0
    LLM_MIN_SECONDS_BETWEEN_CALLS: float = 2.0        # free tier: 30 requests/minute
    LLM_TOKEN_RESERVE: int = 1500                     # wait for the per-minute token bucket below this
    LLM_MAX_RETRIES: int = 5
    LLM_MAX_CALLS_PER_RUN: int = 900                  # hard cap per process (free tier: 1,000 requests/day)
    LLM_CACHE_PATH: Optional[Path] = None             # tuning/eval only (synthetic); refused in production

    # ------------------------------------------------------------------ routing / thresholds (FSD §3.8, BRU-5/6)
    CONFIDENCE_HIGH: float = 0.85
    CONFIDENCE_MEDIUM: float = 0.65
    CODE_CONFIDENCE_THRESHOLDS: Dict[str, float] = {}
    MED_PARSE_CONFIDENCE_MIN: float = 0.80
    MANDATORY_REVIEW_RISK_CLASSES: List[str] = ["high_alert", "controlled"]
    OCR_CONFIDENCE_THRESHOLD: float = 0.80
    OCR_STRICT_MED_THRESHOLD: float = 0.90
    OCR_ILLEGIBLE_BELOW: float = 0.50          # below this a word is shown as [illegible] (never guessed)
    OCR_ENGINES: List[str] = ["rapidocr", "tesseract"]   # priority order; only installed ones are used
    OCR_TEXT_LAYER_MIN_CHARS: int = 20         # PDF pages with fewer text-layer chars are OCR'd
    OCR_RENDER_DPI: int = 300
    OCR_UPSCALE_BELOW_PX: int = 1600           # photos with a shorter long side are OCR'd at OCR_UPSCALE_FACTOR
    OCR_UPSCALE_FACTOR: float = 2.0
    OCR_PREPROCESS: bool = True                # F6: deskew + sideways-page detection before OCR
    OCR_RAPIDOCR_DET_MODEL: str = "small"      # small (bundled) | medium (download; GPU recommended)
    OCR_RAPIDOCR_REC_MODEL: str = "small"
    # Vision-LLM transcription of handwriting (external API). OFF by default. Client decision
    # 2026-11-25: never on PHI - it runs only when EXTERNAL_APIS_ENABLED is true AND the tenant is
    # marked synthetic. Identifiers found by local OCR are still blacked out before sending.
    VISION_LLM_ENABLED: bool = False
    VISION_LLM_MODEL: str = "claude-opus-5-5"
    VISION_LLM_EFFORT: str = "high"            # low | medium | high | xhigh | max
    VISION_LLM_MODE: str = "fallback"          # fallback (only when local OCR is poor) | always
    VISION_LLM_TRIGGER_FLAGGED_SHARE: float = 0.10   # fallback: share of flagged local words that triggers it
    VISION_LLM_REDACT_PHI: bool = True
    VISION_LLM_TIMEOUT_SECONDS: float = 180.0
    DEFAULT_TENANT_ID: str = "default_tenant"
    DEFAULT_JURISDICTION: str = "US"
    UNCERTAIN_DIAGNOSIS_POLICY: str = "do_not_code"  # do_not_code (outpatient, OCG IV.H) | code_as_confirmed (inpatient, II.H)

    # ------------------------------------------------------------------ feature flags
    FEATURE_NARRATIVE_NER: bool = True
    FEATURE_CLINICAL_CHECKS: bool = True
    FEATURE_CROSSWALKS: bool = True

    @model_validator(mode="after")
    def _derive(self):
        b = Path(self.BASE_DIR)
        self.DATA_DIR = Path(self.DATA_DIR or b / "data")
        self.TERMINOLOGY_DIR = Path(self.TERMINOLOGY_DIR or self.DATA_DIR / "terminologies")
        self.SAFETY_DIR = Path(self.SAFETY_DIR or self.DATA_DIR / "safety_rules")
        self.GUIDELINE_DIR = Path(self.GUIDELINE_DIR or self.DATA_DIR / "guidelines")
        self.KNOWLEDGE_DIR = Path(self.KNOWLEDGE_DIR or self.DATA_DIR / "knowledge")
        self.BUILD_DIR = Path(self.BUILD_DIR or self.DATA_DIR / "build")
        self.ICD_EMBEDDING_CACHE_DIR = Path(self.ICD_EMBEDDING_CACHE_DIR or self.BUILD_DIR / "models")
        self.RUNTIME_DIR = Path(self.RUNTIME_DIR or self.DATA_DIR / "runtime")
        self.RAW_STORE_DIR = Path(self.RAW_STORE_DIR or self.RUNTIME_DIR / "raw_store")
        self.AUDIT_LOG_DIR = Path(self.AUDIT_LOG_DIR or b / "audit_logs")
        self.AUDIT_ANCHOR_FILE = Path(self.AUDIT_ANCHOR_FILE) if self.AUDIT_ANCHOR_FILE else None
        # RB-45: no calibrator by default (a dev-fitted one did not transfer to synthetic_v1; ADR 0006).
        # Set explicitly to use a fitted file; it is applied only within its applies_to scope.
        self.CALIBRATION_PATH = Path(self.CALIBRATION_PATH) if self.CALIBRATION_PATH else None
        if not self.DATABASE_URL:
            self.DATABASE_URL = f"sqlite:///{(self.RUNTIME_DIR / 'app.db').as_posix()}"
        if self.ENVIRONMENT == "production":
            if not self.JWT_SECRET or len(self.JWT_SECRET) < 32:
                raise ValueError("CLINICAL_AGENT_JWT_SECRET (>= 32 chars) is required in production")
            if not self.AUTH_ENABLED:
                raise ValueError("AUTH_ENABLED cannot be false in production")
            if "*" in self.CORS_ALLOWED_ORIGINS:
                raise ValueError("Wildcard CORS origin is not allowed in production")
            if 0 < self.RETENTION_AUDIT_DAYS < 2190:
                raise ValueError("RETENTION_AUDIT_DAYS must be 0 (keep) or at least 2190 days (six years, "
                                 "HIPAA 45 CFR 164.316(b)(2)(i)) in production")
            if self.MALWARE_SCANNER == "none":
                raise ValueError("MALWARE_SCANNER must be configured in production (FR-102)")
            if self.KNOWLEDGE_BASE_CLASS not in ("licensed", "pharmacist_reviewed") or not self.KNOWLEDGE_BASE_NAME:
                raise ValueError("production needs KNOWLEDGE_BASE_CLASS=licensed or pharmacist_reviewed, and "
                                 "KNOWLEDGE_BASE_NAME: the development knowledge base is not for clinical use "
                                 "(client decisions 2026-11-25 and 2026-11-26)")
            if self.FHIR_PUSH_ENABLED and not str(self.FHIR_PUSH_BASE_URL or "").startswith("https://"):
                raise ValueError("FHIR_PUSH_BASE_URL must use https in production")
            url = str(self.DATABASE_URL)
            if not url.startswith("postgresql"):
                raise ValueError("production needs PostgreSQL (client decision 2026-11-25); SQLite is for local "
                                 "development and tests only")
            if self.DATABASE_REQUIRE_TLS and not re.search(r"[?&]sslmode=verify-(full|ca)(&|$)", url):
                raise ValueError("production DATABASE_URL must verify the server certificate: add "
                                 "?sslmode=verify-full (HIPAA 45 CFR 164.312(e)(1)), or set DATABASE_REQUIRE_TLS=false "
                                 "only for a database on the same host / private container network")
            if self.AUDIT_BACKEND != "database":
                raise ValueError("production needs AUDIT_BACKEND=database (one chain for all hosts, append-only role)")
            if not (self.AUDIT_ANCHOR_FILE or self.AUDIT_ANCHOR_WEBHOOK_URL):
                raise ValueError("production needs AUDIT_ANCHOR_FILE or AUDIT_ANCHOR_WEBHOOK_URL so the audit chain "
                                 "head is kept outside the database")
            if self.EXTERNAL_APIS_ENABLED:
                raise ValueError("EXTERNAL_APIS_ENABLED is not allowed in production: external APIs may only "
                                 "receive synthetic data (client decision 2026-11-25)")
        return self

    def public_view(self) -> Dict[str, Any]:
        """Settings safe to show to admins (no secrets, no credentials in URLs)."""
        hidden = {"AUDIT_ANCHOR_WEBHOOK_URL", "OPENFDA_API_KEY", "JWT_SECRET", "LLM_SELF_HOSTED_API_KEY", "FHIR_PUSH_TOKEN", "FHIR_PUSH_CLIENT_SECRET"}
        out = {}
        for k, v in self.model_dump().items():
            if k in hidden:
                out[k] = "***" if v else None
            elif k == "DATABASE_URL" and v and "@" in str(v):
                out[k] = str(v).split("://")[0] + "://***@" + str(v).split("@", 1)[1]
            else:
                out[k] = str(v) if isinstance(v, Path) else v
        return out


settings = Settings()
