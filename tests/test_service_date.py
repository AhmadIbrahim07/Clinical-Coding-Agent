"""
Date of service read from a labelled line in the note (user request 2026-11-26).

The ICD-10-CM edition is chosen by date of service (BRU-7). When the submitter gives no date, a
clearly labelled line in the note is used ("Date:", "Date of service:", "DOS:", "Visit date:",
"Encounter date:", "Consultation date:"). Abstain over guess:
- the submitted date always wins over the note;
- a numeric date that reads two ways (03/11/2026: 3 Nov or 11 Mar) is not used and is flagged;
- a date in the future, an impossible date, conflicting labelled dates: not used, flagged;
- other dates (birth, admission, report) are never taken as the date of service.
"""
from datetime import date

import pytest

from src.nlp.service_date import extract_service_date
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator

TODAY = date(2026, 11, 26)


@pytest.mark.parametrize("line,expected", [
    ("Date: 2026-11-03", "2026-11-03"),
    ("Date of service: 3 Nov 2026", "2026-11-03"),
    ("Visit date: November 3, 2026", "2026-11-03"),
    ("DOS: 11/23/2026", "2026-11-23"),            # only month/day reads
    ("Date: 23/11/2026", "2026-11-23"),           # only day/month reads
    ("Date - 23.11.2026", "2026-11-23"),
    ("Encounter date: 2026-11-03  Time: 10:30", "2026-11-03"),
    ("Date: 11/11/2026", "2026-11-11"),           # same either way
    ("  2. Consultation Date : 03-Nov-2026", "2026-11-03"),
])
def test_labelled_dates(line, expected):
    d, flags = extract_service_date(f"PATIENT NOTE\n{line}\nDiagnosis: Fever\n", today=TODAY)
    assert d == expected and flags == []


@pytest.mark.parametrize("line,flag", [
    ("Date: 03/11/2026", "date_of_service_ambiguous_in_text"),
    ("Date: 2026-12-25", "date_of_service_in_future"),
    ("Date: 2026-02-30", "date_of_service_unreadable_in_text"),
    ("Date: yesterday", "date_of_service_unreadable_in_text"),
    ("Date: 05/06/26", "date_of_service_unreadable_in_text"),   # two-digit year: not guessed
    ("Date: 1975-01-01", "date_of_service_implausible"),
])
def test_unusable_dates_are_flagged_not_guessed(line, flag):
    d, flags = extract_service_date(f"{line}\nDiagnosis: Fever\n", today=TODAY)
    assert d is None and flags == [flag]


def test_other_dates_are_not_the_date_of_service():
    text = "Date of birth: 1990-01-01\nDOB: 1990-01-01\nDate of admission: 2026-11-01\nReport date 2026-11-02\nDiagnosis: Fever\n"
    assert extract_service_date(text, today=TODAY) == (None, [])


def test_conflicting_labelled_dates_are_not_used():
    d, flags = extract_service_date("Date: 2026-11-03\nVisit date: 2026-11-04\n", today=TODAY)
    assert d is None and flags == ["date_of_service_conflicting_in_text"]
    assert extract_service_date("Date: 2026-11-03\nDOS: 3 Nov 2026\n", today=TODAY) == ("2026-11-03", [])


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


NOTE = "Date: 2026-11-03\nAllergies: NKDA\nDiagnosis:\n1. Essential hypertension\nRx:\nTab Amlodipine 5mg OD x 30 days\n"


def test_pipeline_uses_the_note_date(orch):
    r = orch.process_document(NOTE)
    assert r.date_of_service == "2026-11-03" and r.date_of_service_source == "document_text"
    assert not any(f.startswith("date_of_service") for f in r.routing_reasons)


def test_submitted_date_wins(orch):
    r = orch.process_document(NOTE, date_of_service="2026-10-15")
    assert r.date_of_service == "2026-10-15" and r.date_of_service_source == "submitted"


def test_ambiguous_note_date_keeps_the_review_flags(orch):
    r = orch.process_document(NOTE.replace("2026-11-03", "03/11/2026"))
    assert r.date_of_service is None and r.date_of_service_source is None
    assert "date_of_service_ambiguous_in_text" in r.routing_reasons
    assert "date_of_service_not_documented" in r.routing_reasons


def test_document_record_gets_the_note_date_for_fhir():
    import uuid
    from src.storage.db import Document, session
    from tests.helpers import auth_client
    c = auth_client()
    body = c.post("/v1/documents", json={"text": NOTE + f"Ref {uuid.uuid4().hex}"}).json()
    with session() as s:
        assert s.get(Document, body["document_id"]).date_of_service == "2026-11-03"
