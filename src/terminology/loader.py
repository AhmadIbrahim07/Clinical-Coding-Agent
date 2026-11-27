"""
Unified Terminology Loader
Complies with FSD §3.5 and §2 (Cross-cutting services).
"""

from src.terminology.icd_service import ICDService
from src.terminology.rx_service import RxService

_icd_instance = None
_rxnorm_instance = None


def get_icd_catalog() -> ICDService:
    """Edition registry (store-backed when built, JSON stub otherwise)."""
    global _icd_instance
    if _icd_instance is None:
        _icd_instance = ICDService()
    return _icd_instance


def get_rxnorm_catalog() -> RxService:
    """Drug terminology (RxNorm store when built, JSON stub otherwise)."""
    global _rxnorm_instance
    if _rxnorm_instance is None:
        _rxnorm_instance = RxService()
    return _rxnorm_instance


def describe_terminology():
    return {"icd": get_icd_catalog().describe(), "rxnorm": get_rxnorm_catalog().describe()}


def reload_terminology():
    """Reload built stores in place (BR-044). Catalog objects are shared, so callers see the new data."""
    get_icd_catalog().reload()
    get_rxnorm_catalog().reload()
    return describe_terminology()
