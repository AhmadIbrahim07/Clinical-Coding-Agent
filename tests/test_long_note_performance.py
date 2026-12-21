"""RB-55: a long note must finish in bounded time, and an oversized one is refused, never left to hang.

A 100,000-character note of short repeated lines took over 1,000 s (held-out v2): every line under one heading
became a diagnosis candidate, each retrieval repeated the same full search, and a per-diagnosis walk up the block
to find its sub-heading made the cost grow with the square of the block length. The notes here are written
fresh (no held-out string): routine filler sentences repeated to 100,000 characters, under a section heading
and with no heading at all.

The budget is for the development laptop (ADR 0006: CPU-only T460s) with the FY2027 store; on the stub catalog
(CI) the same notes run far below it.
"""
import time

import pytest

from src.config import settings
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator, DocumentTooLarge

BUDGET_S = 30.0
FILLER = [
    "Patient attended with a relative.",
    "Observations taken by the ward nurse.",
    "Plan discussed and agreed with the patient.",
    "Leaflet on healthy eating given.",
    "Safety-net advice given verbally.",
    "Follow-up arranged in six weeks.",
    "Tolerating oral fluids well.",
    "All questions addressed.",
]


def long_note(heading: str = "History:", chars: int = 100_000) -> str:
    head = "Date: 01/11/2026\n62Y\nmale\n" + (f"{heading}\n" if heading else "")
    tail = "Essential hypertension\nTab Amlodipine 5 mg OD x 30 days\nAllergies:\nNo known drug allergies\n"
    lines, i = [], 0
    while len(head) + sum(len(x) + 1 for x in lines) + len(tail) < chars:
        lines.append(FILLER[(i * 5 + i // 8) % len(FILLER)])   # varied order, like a pasted record
        i += 1
    return head + "\n".join(lines) + "\n" + tail


@pytest.fixture(scope="module")
def orch():
    o = ClinicalPipelineOrchestrator()
    o.process_document("Age: 50\nHypertension\n", document_id="warm", date_of_service="2026-11-01")
    return o


@pytest.mark.parametrize("heading", ["Complaints:", ""], ids=["under_complaints_heading", "no_heading"])
def test_100k_character_note_finishes_within_budget(orch, heading):
    text = long_note(heading)
    assert len(text) >= 100_000
    t = time.perf_counter()
    result = orch.process_document(text, document_id="rb55", date_of_service="2026-11-01")
    elapsed = time.perf_counter() - t
    assert elapsed < BUDGET_S, f"{len(text)}-character note took {elapsed:.1f} s (budget {BUDGET_S:.0f} s)"
    # still a complete result: every line accounted for, the real diagnosis and medication found
    assert len(result.line_accounting) == len([ln for ln in text.splitlines() if ln.strip()])
    assert any("hypertension" in d.documented_text.lower() for d in result.diagnoses)
    assert any("amlodipine" in m.raw_text.lower() for m in result.medications)


def test_oversized_document_is_refused_with_a_clear_message(orch):
    text = long_note("History:", chars=settings.MAX_DOCUMENT_CHARS + 1_000)
    with pytest.raises(DocumentTooLarge) as e:
        orch.process_document(text, document_id="rb55-big", date_of_service="2026-11-01")
    msg = str(e.value)
    assert f"{settings.MAX_DOCUMENT_CHARS:,}" in msg and f"{len(text):,}" in msg


def test_repeated_search_is_memoised_and_returns_independent_copies():
    """The same query on the same store gives the same channels; a caller changing its copy changes nothing."""
    from src.terminology.loader import get_icd_catalog
    svc = get_icd_catalog()
    if svc.backend != "store":
        pytest.skip("needs the ICD-10-CM store")
    cat = svc.select("2026-11-01").catalog
    a = cat.search_channels("Follow-up arranged in six weeks.")
    a["bm25"]["ZZZ"] = (9.9, "x")
    a["exact"].clear()
    b = cat.search_channels("Follow-up arranged in six weeks.")
    assert "ZZZ" not in b["bm25"]
    assert b == cat._search_channels_uncached("Follow-up arranged in six weeks.")


def test_api_refuses_oversized_text_before_storing_it():
    from tests.helpers import auth_client
    c = auth_client()
    text = long_note("History:", chars=settings.MAX_DOCUMENT_CHARS + 500)
    r = c.post("/v1/documents", json={"text": text, "document_id": "rb55-api-too-long"})
    assert r.status_code == 413, r.text
    d = r.json()["detail"]
    assert d["status"] == "text_too_long" and d["limit"] == settings.MAX_DOCUMENT_CHARS
    assert d["characters"] == len(text) and "submit it as separate documents" in d["message"]
    assert c.get("/v1/documents/rb55-api-too-long/status").status_code == 404          # nothing stored


def test_upload_whose_text_is_too_long_is_stored_but_not_analysed():
    from tests.helpers import auth_client
    c = auth_client()
    text = long_note("History:", chars=settings.MAX_DOCUMENT_CHARS + 500)
    r = c.post("/v1/documents/upload", files={"file": ("long.txt", text.encode("utf-8"), "text/plain")})
    assert r.status_code == 422, r.text
    d = r.json()["detail"]
    assert d["status"] == "text_too_long" and "not analysed" in d["message"]


# ---- the indexes give exactly the answer of the scans they replace (randomised against the old code) ----
import random  # noqa: E402

from src.coding import plausibility as PL  # noqa: E402
from src.nlp import line_accounting as LA  # noqa: E402


def _random_text(rng: random.Random) -> str:
    pieces = ["Right knee:", "Diagnosis:", "Complaints:", "| 1 | Gout | Left |", "", "Pain", "Swelling noted",
              "Osteoarthritis of knee", "History:", "left", "Hypertension, diabetes"]
    return "\n".join(rng.choice(pieces) for _ in range(rng.randint(1, 40)))


def _random_spans(rng: random.Random, n_text: int, k: int, long_ok: bool = True):
    out = []
    for _ in range(k):
        if rng.random() < 0.1:
            out.append(None)
            continue
        a = rng.randint(0, max(0, n_text - 1))
        ln = rng.choice([0, 1, 3, 8, 20]) if not long_ok or rng.random() < 0.9 else rng.randint(50, 3000)
        out.append((a, min(n_text, a + ln)))
    return out


def _old_owning_heading(text, line_start):
    from src.nlp.preprocessor import SECTION_PATTERNS
    pos = line_start
    while pos > 0:
        prev_end = pos - 1
        prev_start = text.rfind("\n", 0, prev_end) + 1
        line = text[prev_start:prev_end].strip()
        if not line or any(p.search(line) for _, p in SECTION_PATTERNS):
            return None
        if line.endswith(":"):
            return prev_start, prev_end
        pos = prev_start
    return None


def test_owning_heading_memo_matches_the_walk():
    rng = random.Random(55)
    for _ in range(300):
        text = _random_text(rng)
        starts = [0] + [i + 1 for i, ch in enumerate(text) if ch == "\n"]
        rng.shuffle(starts)                      # any query order fills the memo the same way
        for ls in starts:
            assert PL._owning_heading(text, ls) == _old_owning_heading(text, ls), (text, ls)


def test_line_neighbours_give_the_same_evidence_scope():
    rng = random.Random(56)
    for _ in range(300):
        text = _random_text(rng)
        spans = _random_spans(rng, len(text), rng.randint(0, 25))
        nb = PL.line_neighbours(text, spans)
        for i, span in enumerate(spans):
            full = [s for j, s in enumerate(spans) if s and j != i]
            if not span:
                assert nb[i] == full
                continue
            assert PL.evidence_scope(text, span, nb[i]) == PL.evidence_scope(text, span, full), (text, spans, i)


def test_line_accounting_indexes_match_the_scans():
    rng = random.Random(57)
    reasons = ["diagnosis", "medication", "allergy", "advice", "", "diagnosis_repeated"]
    for _ in range(300):
        n = rng.randint(1, 4000)
        used = [(s[0], s[1], rng.choice(reasons)) for s in _random_spans(rng, n, rng.randint(0, 40)) if s]
        fo = LA._FirstOverlap(used)
        sec = [("S", a, a + 5, "c") for a in (rng.randint(0, n) for _ in range(rng.randint(0, 40)))]
        ent = LA._entries_by_start(sec)
        for _ in range(40):
            a = rng.randint(0, n)
            span = (a, a + rng.choice([0, 1, 10, 60]))
            assert fo.find(span) == next((r for s, e, r in used if LA._overlaps(span, (s, e))), None)
            assert ent(*span) == [x for x in sec if span[0] <= x[1] < span[1]]
