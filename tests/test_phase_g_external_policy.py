"""
Phase G1: external-API policy (client decision 2026-11-25): "No external AI on PHI. External APIs
only on synthetic data, behind a config flag, default off."

- One master switch, EXTERNAL_APIS_ENABLED (default false), covers every outbound call that can
  carry document-derived content: the vision LLM, live RxNav lookups and any LLM provider.
- Even when it is on, a call is allowed only for a tenant whose data_class is "synthetic".
  Every tenant is "real" unless an admin marks it synthetic (audited config change).
- Production refuses EXTERNAL_APIS_ENABLED=true outright.
- The earlier "PHI approved under a BAA" path for the vision LLM no longer exists.
"""
import pytest

from tests.helpers import PRODUCTION_BASE as PB

from src.config import Settings, settings
from src.security.external_policy import external_block_reason
from src.storage.tenants import TenantSettings, get_tenant_settings, put_tenant_settings


def _tenant(name, data_class):
    put_tenant_settings(name, TenantSettings(data_class=data_class), "test")
    return name


def test_default_is_off_and_tenants_are_real():
    assert settings.EXTERNAL_APIS_ENABLED is False
    assert TenantSettings().data_class == "real"
    assert external_block_reason("anything") == "external_apis_disabled"
    with pytest.raises(ValueError):
        TenantSettings(data_class="mostly_synthetic")


def test_only_synthetic_tenants_when_enabled(monkeypatch):
    monkeypatch.setattr(settings, "EXTERNAL_APIS_ENABLED", True)
    assert external_block_reason(_tenant("t_g1_real", "real")) == "tenant_not_synthetic"
    assert external_block_reason(_tenant("t_g1_synth", "synthetic")) is None
    assert external_block_reason(None) == "no_tenant_context"
    assert get_tenant_settings("t_g1_synth").data_class == "synthetic"


def test_production_refuses_external_apis():
    with pytest.raises(ValueError):
        Settings(**PB, EXTERNAL_APIS_ENABLED=True)
    Settings(**PB)


def test_rxnav_live_lookup_obeys_policy(monkeypatch):
    import httpx
    from src.terminology.rxnav_client import RxNavClient
    calls = []

    class R:
        status_code = 200

        @staticmethod
        def json():
            return {"drugGroup": {"conceptGroup": []}}

    def fake_get(*a, **k):
        calls.append(a)
        return R()
    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(settings, "RXNAV_LIVE_ENABLED", True)
    monkeypatch.setattr(settings, "EXTERNAL_APIS_ENABLED", True)
    client = RxNavClient()
    client.cache = {}
    client.lookup_drug("Zzyzxinol", tenant_id=_tenant("t_g1_real2", "real"))
    assert calls == []                                            # real tenant: no network call
    client.lookup_drug("Zzyzxinol", tenant_id=_tenant("t_g1_synth2", "synthetic"))
    assert len(calls) == 1


def test_external_llm_providers_are_refused(monkeypatch):
    from src.llm import provider as P
    monkeypatch.setattr(settings, "LLM_PROVIDER", "some-cloud-api")
    with pytest.raises(P.LLMDisabled, match="not permitted"):
        P.get_provider()
