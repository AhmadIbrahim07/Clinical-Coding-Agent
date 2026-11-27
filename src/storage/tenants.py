"""
Per-tenant configuration (D2): ICD jurisdiction, language, routing thresholds, formulary.
Stored in tenant_config; unset fields fall back to global settings. Changes are audited.
"""

import json
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from src.config import settings
from src.storage.db import TenantConfig, session


class TenantSettings(BaseModel):
    jurisdiction: str = Field(default_factory=lambda: settings.DEFAULT_JURISDICTION)
    language: str = "en"
    confidence_high: float = Field(default_factory=lambda: settings.CONFIDENCE_HIGH, ge=0.5, le=1.0)
    code_confidence_thresholds: Dict[str, float] = Field(default_factory=lambda: dict(settings.CODE_CONFIDENCE_THRESHOLDS))
    formulary: Optional[List[str]] = None  # RxNorm ingredient names; None = no formulary restriction
    # F4 (FSD M8): share of accepted quick-approval documents sent for a random second review
    audit_sample_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    # G1: "synthetic" lets this tenant use external APIs when EXTERNAL_APIS_ENABLED is on (never real data)
    data_class: Literal["real", "synthetic"] = "real"

    @field_validator("jurisdiction")
    @classmethod
    def _known(cls, v):
        if v.upper() not in settings.JURISDICTION_CODE_SYSTEMS:
            raise ValueError(f"jurisdiction must be one of {sorted(settings.JURISDICTION_CODE_SYSTEMS)}")
        return v.upper()


def get_tenant_settings(tenant_id: str) -> TenantSettings:
    with session() as s:
        row = s.get(TenantConfig, tenant_id)
    return TenantSettings(**json.loads(row.config_json)) if row else TenantSettings()


def put_tenant_settings(tenant_id: str, cfg: TenantSettings, updated_by: str) -> TenantSettings:
    with session() as s:
        row = s.get(TenantConfig, tenant_id)
        if row:
            row.config_json, row.updated_by = cfg.model_dump_json(), updated_by
        else:
            s.add(TenantConfig(tenant_id=tenant_id, config_json=cfg.model_dump_json(), updated_by=updated_by))
        s.commit()
    return cfg
