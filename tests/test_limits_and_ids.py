"""RB-56 (ICD coding time budget) and RB-57 (client document id length).

RB-56: a note at the size limit made of distinct lines that match nothing costs a full ICD search per line (about
0.35 s wall each on the T460s), so 200,000 characters would occupy a worker for most of an hour. ICD retrieval now
has a per-document time budget (settings.ICD_CODING_TIME_BUDGET_S). When it runs out, the mentions not yet searched
are left uncoded and flagged, their lines are flagged "not coded: time budget exceeded", and the note goes to
review. Medications, allergies and every safety check always run in full.

RB-57: documents.id and the audit document_id are String(64). A longer client id gave HTTP 500 on PostgreSQL
(SQLite does not enforce the length). It is now refused at the API with 422. CI runs this file on both backends.
"""
import random
import time

import pytest

from src.config import settings
from src.evaluation.robustness.invariants import line_accounting_problems
from src.pipeline.orchestrator import BUDGET_FLAG, BUDGET_REASON, ClinicalPipelineOrchestrator
from src.schemas.canonical import AlertType

WORDS = ("lantern meadow copper ribbon harbor pencil basket violin garden window ticket parcel marble saddle kettle "
         "orchard velvet compass anchor bucket feather candle hammer island jacket ladder mirror napkin pebble quiver "
         "rocket tunnel umbrella wagon").split()
HEAD = "Date: 01/11/2026\n62Y\nmale\n"
FIRST = "Type 2 diabetes mellitus\n"           # coded before the budget runs out
TAIL = ("Diagnosis:\nEssential hypertension\nRx:\nTab Warfarin 5 mg OD x 30 days\nTab Ibuprofen 400 mg TDS x 5 days\n"
        "Cap Amoxicillin 500 mg TDS x 5 days\nAllergies:\nPenicillin\n")


def distinct_lines_note(heading: str, chars: int = 199_000, seed: int = 56) -> tuple:
    """Unique lines of ordinary non-clinical words (no two the same, so no search is memoised)."""
    rng, seen, lines = random.Random(seed), set(), []
    size = len(HEAD) + len(heading) + len(FIRST) + len(TAIL)
    while size < chars:
        line = " ".join(rng.sample(WORDS, 3))
        if line in seen:
            continue
        seen.add(line)
        lines.append(line)
        size += len(line) + 1
    return HEAD + heading + FIRST + "\n".join(lines) + "\n" + TAIL, lines


@pytest.fixture(scope="module")
def orch():
    o = ClinicalPipelineOrchestrator()
    o.process_document("Age: 50\nHypertension\n", document_id="warm", date_of_service="2026-11-01")
    return o


@pytest.fixture
def counted(orch, monkeypatch):
    """Counts ICD searches. On the stub catalog (CI) a search is far faster than on the store, so each is slowed
    to store speed there, so that the budget is reached on every backend."""
    calls = []
    orig = orch.icd_retriever.retrieve_for_diagnosis
    slow = orch.icd_service.backend != "store"

    def wrapped(diag, catalog=None):
        calls.append(diag.documented_text)
        if slow:
            time.sleep(0.05)
        return orig(diag, catalog=catalog)

    monkeypatch.setattr(orch.icd_retriever, "retrieve_for_diagnosis", wrapped)
    return calls


def _lines(text, accounting):
    return {text[a.start:a.end]: a for a in accounting}


@pytest.mark.parametrize("heading", ["Diagnosis:\n", ""], ids=["headed", "unheaded"])
def test_200k_distinct_lines_stop_at_the_budget_and_every_line_is_accounted_for(orch, counted, monkeypatch, heading):
    budget = 5.0
    monkeypatch.setattr(settings, "ICD_CODING_TIME_BUDGET_S", budget)
    text, filler = distinct_lines_note(heading)
    assert len(text) >= 199_000 and len(text) <= settings.MAX_DOCUMENT_CHARS
    t = time.perf_counter()
    r = orch.process_document(text, document_id="rb56", date_of_service="2026-11-01")
    elapsed = time.perf_counter() - t
    print(f"\n{len(text):,} chars, {len(filler):,} lines, {len(counted)} searched, {elapsed:.1f} s")

    # finished near the budget, not after one search per line
    assert elapsed < budget + 15, f"took {elapsed:.1f} s with a {budget:.0f} s ICD budget"
    assert 0 < len(counted) < len(filler)

    # I14: every line accounted for, and every line not searched says why
    assert line_accounting_problems(text, r.line_accounting) == []
    by_line = _lines(text, r.line_accounting)
    searched = set(counted)
    skipped = [ln for ln in filler if ln not in searched]
    assert skipped
    for ln in skipped:
        a = by_line[ln]
        assert (a.status, a.reason) == ("flagged", BUDGET_REASON), (ln, a)
    # Search order: mentions under a heading first, then unheaded candidates, each in document order.
    t2dm = next(d for d in r.diagnoses if d.documented_text == "Type 2 diabetes mellitus")
    htn = next(d for d in r.diagnoses if d.documented_text == "Essential hypertension")
    if heading:
        # all under headings: the first is coded; the last, after the cut-off, is kept uncoded and flagged
        assert t2dm.codes and BUDGET_FLAG not in t2dm.rule_flags
        assert htn.codes == [] and BUDGET_FLAG in htn.rule_flags
        assert by_line["Essential hypertension"].reason == BUDGET_REASON
    else:
        # the headed diagnosis at the end is searched before the unheaded filler; an unheaded mention not
        # searched is dropped with its line flagged (as RB-10 does for one with no candidate)
        assert htn.codes and BUDGET_FLAG not in htn.rule_flags
        assert not any(BUDGET_FLAG in d.rule_flags for d in r.diagnoses)

    # medication, allergy and safety engine ran in full, whatever the budget did
    assert {m.generic_name for m in r.medications} >= {"Warfarin", "Ibuprofen", "Amoxicillin"}
    types = {(a.alert_type, a.severity.value) for a in r.safety_alerts}
    assert (AlertType.DRUG_ALLERGY, "contraindicated") in types
    assert (AlertType.DDI, "major") in types

    # the note goes to review, and the review flag gives the count of mentions not coded
    assert r.overall_status.value in ("mandatory_review", "hold_verify_prescriber")
    flag = next(f for f in r.review_flags if f.startswith("icd_time_budget_exceeded:"))
    assert int(flag.split(":")[1]) >= len(skipped)
    assert any(x.startswith("icd_time_budget_exceeded") for x in r.routing_reasons)


def test_budget_zero_codes_nothing_but_runs_every_safety_check(orch, monkeypatch):
    monkeypatch.setattr(settings, "ICD_CODING_TIME_BUDGET_S", 0.0)
    text = HEAD + "Diagnosis:\n" + FIRST + "lantern meadow copper\n" + TAIL
    r = orch.process_document(text, document_id="rb56-zero", date_of_service="2026-11-01")
    assert r.diagnoses and all(d.codes == [] for d in r.diagnoses if d.status.value != "suggested_not_documented")
    for d in r.diagnoses:
        if d.status.value != "suggested_not_documented":
            assert BUDGET_FLAG in d.rule_flags
    by_line = _lines(text, r.line_accounting)
    for ln in ("Type 2 diabetes mellitus", "Essential hypertension"):
        assert (by_line[ln].status, by_line[ln].reason) == ("flagged", BUDGET_REASON)
    assert line_accounting_problems(text, r.line_accounting) == []
    types = {a.alert_type for a in r.safety_alerts}
    assert AlertType.DRUG_ALLERGY in types and AlertType.DDI in types
    assert r.overall_status.value != "ready_for_quick_approval"


def _strip(result):
    """The result without its per-run values (random ids, document id, creation time)."""
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items() if k not in ("id", "document_id", "created_at")}
        if isinstance(x, list):
            return [walk(v) for v in x]
        return x
    return walk(result.model_dump(mode="json"))


def test_budget_not_reached_changes_nothing(orch, monkeypatch):
    text = HEAD + "Diagnosis:\n" + FIRST + TAIL
    monkeypatch.setattr(settings, "ICD_CODING_TIME_BUDGET_S", None)
    off = orch.process_document(text, document_id="rb56-off", date_of_service="2026-11-01")
    monkeypatch.setattr(settings, "ICD_CODING_TIME_BUDGET_S", 60.0)
    on = orch.process_document(text, document_id="rb56-on", date_of_service="2026-11-01")
    assert _strip(on) == _strip(off)
    assert not any(f.startswith("icd_time_budget_exceeded") for f in on.review_flags)


def test_default_budget_is_configurable():
    from src.config import Settings
    assert Settings().ICD_CODING_TIME_BUDGET_S == 60.0
    assert Settings(ICD_CODING_TIME_BUDGET_S=10).ICD_CODING_TIME_BUDGET_S == 10.0


# ------------------------------------------------------------------ RB-57
def test_document_id_over_64_characters_is_a_clear_422_on_every_backend():
    from tests.helpers import auth_client
    c = auth_client()
    long_id = "rb57-" + "x" * 60                     # 65 characters
    r = c.post("/v1/documents", json={"text": "Hypertension\n", "document_id": long_id})
    assert r.status_code == 422, r.text
    err = r.json()["detail"][0]
    assert err["loc"][-1] == "document_id" and "64" in err["msg"]
    assert c.get(f"/v1/documents/{long_id}/status").status_code == 404      # nothing stored


def test_document_id_of_exactly_64_characters_is_stored():
    from tests.helpers import auth_client
    c = auth_client()
    doc_id = "rb57-" + "y" * 59                      # 64 characters
    r = c.post("/v1/documents", json={"text": "Essential hypertension rb57\n", "document_id": doc_id})
    assert r.status_code in (200, 202), r.text
    assert r.json()["document_id"] == doc_id


def test_break_glass_document_id_over_64_characters_is_422():
    from tests.helpers import auth_client
    c = auth_client()
    r = c.post("/v1/break-glass", json={"document_id": "z" * 65, "reason_code": "emergency_treatment",
                                        "justification": "test"})
    assert r.status_code == 422, r.text
    assert any(e["loc"][-1] == "document_id" for e in r.json()["detail"])


def test_has_term_shortcut_gives_the_regex_answer():
    """The ASCII pre-check in has_term never changes an answer (randomised against the bare pattern)."""
    from src.nlp.text_utils import _term_regex, has_term
    rng = random.Random(5601)
    alphabet = ["a", "b", "ab", "ba", "A", "B", " ", "  ", "-", "/", "h/o", "s/p", "1", "\t", "\u00e9", "\u212a", "k"]
    for _ in range(20_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
        term = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 6)))
        expect = bool(text and term.strip()) and _term_regex(term).search(text) is not None
        assert has_term(text, term) == expect, (text, term)
