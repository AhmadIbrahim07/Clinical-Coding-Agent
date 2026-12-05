"""
Gate for the external LLM provider (Groq). Same rules as the vision LLM (src/ocr/vision_llm.py) via
src/security/external_policy.py, plus the API key:

  LLM_PROVIDER == "groq"
  EXTERNAL_APIS_ENABLED is true, ENVIRONMENT != production      (external_block_reason)
  the document's tenant is data_class "synthetic"               (external_block_reason)
  GROQ_API_KEY is set (environment, else the untracked .env)

The tenant of the document being processed travels in a context variable set by
ClinicalPipelineOrchestrator.process_document(tenant_id=...). No tenant -> blocked.
The key is never logged, printed, put in an exception or written to a report.
"""
from __future__ import annotations

import contextvars
import os
from pathlib import Path
from typing import Optional

from src.config import settings

_TENANT: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("llm_tenant", default=None)


def set_tenant(tenant_id: Optional[str]):
    return _TENANT.set(tenant_id)


def reset_tenant(token) -> None:
    _TENANT.reset(token)


def current_tenant() -> Optional[str]:
    return _TENANT.get()


def _dotenv_path() -> Path:
    return Path(settings.BASE_DIR) / ".env"


def groq_api_key() -> Optional[str]:
    """GROQ_API_KEY from the environment, else from the untracked .env (never printed)."""
    key = os.environ.get("GROQ_API_KEY")
    if key:
        return key.strip()
    p = _dotenv_path()
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("GROQ_API_KEY=") and not line.startswith("#"):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                return v or None
    return None


def llm_block_reason(tenant_id: Optional[str] = None) -> Optional[str]:
    """None when a Groq call may be made for this tenant, else the reason it may not."""
    if settings.LLM_PROVIDER != "groq":
        return "provider_not_groq"
    from src.security.external_policy import external_block_reason
    reason = external_block_reason(tenant_id)
    if reason:
        return reason
    if not groq_api_key():
        return "groq_api_key_missing"
    return None


def llm_allowed() -> bool:
    """Whether an LLM feature may call the configured provider for the current document.
    Self-hosted (inside your network) is not gated by tenant; Groq is."""
    if settings.LLM_PROVIDER == "disabled":
        return False
    if settings.LLM_PROVIDER == "groq":
        return llm_block_reason(current_tenant()) is None
    return True
