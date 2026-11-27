"""
External-API policy (G1; client decision 2026-11-25).

"No external AI on PHI. Self-hosted/open models only; external APIs only on synthetic data behind
a config flag, default off."

Every outbound call that can carry document-derived content (vision LLM transcription, live
RxNav lookups, any LLM provider that is not self-hosted) asks external_block_reason(tenant_id)
first and proceeds only when it returns None:

- EXTERNAL_APIS_ENABLED must be true (default false; refused in production by config validation);
- the calling tenant's data_class must be "synthetic" (every tenant is "real" until an admin marks
  it otherwise; the change is audited like any tenant-config change).
"""
from __future__ import annotations

from typing import Optional

from src.config import settings


def external_block_reason(tenant_id: Optional[str]) -> Optional[str]:
    if not settings.EXTERNAL_APIS_ENABLED:
        return "external_apis_disabled"
    if settings.ENVIRONMENT == "production":            # belt and braces; config validation also refuses
        return "production"
    if not tenant_id:
        return "no_tenant_context"
    from src.storage.tenants import get_tenant_settings
    if get_tenant_settings(tenant_id).data_class != "synthetic":
        return "tenant_not_synthetic"
    return None
