"""
Unit Tests for NLM RxNav Terminology Client
"""

from src.terminology.rxnav_client import get_rxnav_client


def test_rxnav_client_lookup_and_fallback():
    client = get_rxnav_client()

    # Test lookup of common drugs (uses cache or embedded fallback if offline)
    res = client.lookup_drug("Metformin")
    assert res is not None
    assert "generic_name" in res
    assert "metformin" in res["generic_name"].lower()
    assert res.get("rxnorm_cui") is not None

    # Test brand name resolution (e.g. Lipitor)
    res2 = client.lookup_drug("Lipitor")
    assert res2 is not None
    assert "rxnorm_cui" in res2


if __name__ == "__main__":
    test_rxnav_client_lookup_and_fallback()
    print("All NLM RxNav tests passed successfully!")
