"""
Unit Tests for HL7 CDS Hooks Service
"""

# Phase D (D2): endpoints require authentication; tests log in via tests.helpers.auth_client.
from fastapi.testclient import TestClient
from src.api.app import app
from tests.helpers import auth_client

client = auth_client(("service",))


def test_cds_hooks_discovery():
    resp = client.get("/cds-services")
    assert resp.status_code == 200
    data = resp.json()
    assert "services" in data
    assert len(data["services"]) > 0
    service = data["services"][0]
    assert service["id"] == "medication-prescribe"
    assert service["hook"] == "order-select"


def test_cds_hooks_order_select_interaction():
    # Simulating ordering Simvastatin when patient already on Clarithromycin
    payload = {
        "hook": "order-select",
        "hookInstance": "test-uuid-12345",
        "context": {
            "patientId": "p-101",
            "draftOrders": {
                "entry": [
                    {
                        "resource": {
                            "resourceType": "MedicationRequest",
                            "medicationCodeableConcept": {"text": "Tab Simvastatin 40mg"}
                        }
                    }
                ]
            }
        },
        "prefetch": {
            "medications": {
                "entry": [
                    {
                        "resource": {
                            "resourceType": "MedicationRequest",
                            "medicationCodeableConcept": {"text": "Tab Clarithromycin 500mg"}
                        }
                    }
                ]
            }
        }
    }

    resp = client.post("/cds-services/medication-prescribe", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert "cards" in data
    assert len(data["cards"]) > 0

    # Must generate critical indicator card for Simvastatin + Clarithromycin
    card = data["cards"][0]
    assert card["indicator"] == "critical"
    assert "Simvastatin" in card["summary"]
    assert "Clarithromycin" in card["summary"]


if __name__ == "__main__":
    test_cds_hooks_discovery()
    test_cds_hooks_order_select_interaction()
    print("All CDS Hooks tests passed successfully!")
