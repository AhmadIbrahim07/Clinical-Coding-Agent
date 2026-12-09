"""
Property tests: the safety invariants (src/evaluation/robustness/invariants.py) must hold for any
generated note. Hypothesis draws the perturbation toggles, so a failure shrinks to the smallest set
of perturbations that still breaks an invariant.

- A violation that no known-gap entry covers FAILS (new failure).
- Every registered known gap is replayed on its example note as a STRICT xfail: once the gap is fixed
  the test xpasses, fails, and forces the registry entry (and its BACKLOG item) to be closed.

Profiles (tests/conftest.py): ci = 200 derandomized examples; HYPOTHESIS_PROFILE=full for 2,000+.
Flags off throughout.
"""
import pytest
from hypothesis import given, strategies as st

from src.config import settings
from src.evaluation.robustness import generator as G, invariants as I, known_gaps as KG, phrases_dev as D

_ORCH = None


def _orch():
    global _ORCH
    if _ORCH is None:
        from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
        _ORCH = ClinicalPipelineOrchestrator()
    return _ORCH


@pytest.fixture(autouse=True, scope="module")
def _flags_off():
    saved = {k: getattr(settings, k) for k in ("EXTERNAL_APIS_ENABLED", "ICD_EMBEDDINGS_ENABLED", "ICD_RERANKER_ENABLED")}
    for k in saved:
        setattr(settings, k, False)
    yield
    for k, v in saved.items():
        setattr(settings, k, v)


specs = st.builds(
    G.NoteSpec,
    seed=st.integers(0, 10 ** 7), area=st.sampled_from(D.AREAS), profile=st.just("dev"),
    n_present=st.integers(1, 4), n_not_active=st.integers(0, 2), scenario=st.booleans(),
    heading_mode=st.sampled_from(G.HEADING_MODES), shuffle_sections=st.booleans(),
    layout=st.sampled_from(G.LAYOUTS), abbreviate=st.booleans(), typo=st.booleans(),
    unit_style=st.sampled_from(G.UNIT_STYLES), n_labs=st.integers(0, 3), date_style=st.integers(0, 4),
    age_style=st.integers(0, 3), sex_style=st.integers(0, 4), pregnancy_statement=st.booleans(),
    empty_fields=st.booleans(), long_note=st.just(False),          # long notes: corpus run (1%)
    duplicate_lines=st.booleans(), odd_chars=st.booleans(), copy_paste=st.booleans(), urdu=st.booleans(),
    roman_urdu=st.booleans(), contradiction=st.booleans(), injection=st.booleans(),
    missing_frequency=st.booleans())


def _violations(spec):
    rec, truth = G.generate(spec)
    vs = I.check(rec, truth, I.run_note(_orch(), rec))
    return rec, truth, vs


@given(spec=specs)
def test_invariants_hold_or_are_registered_gaps(spec):
    rec, truth, vs = _violations(spec)
    gaps = KG.classify(vs, rec.tags, truth.area)
    new = [f"{v.id}: {v.detail}" for v, g in zip(vs, gaps) if g is None]
    assert not new, f"{rec.record_id} {rec.tags}\n" + "\n".join(new)


def _example_spec(record_id: str) -> G.NoteSpec:
    """rb-dev-<area>-<seed>; corpus seed s, index i -> spec seed s*100000+i."""
    n = int(record_id.rsplit("-", 1)[1])
    seed, i = divmod(n, 100_000)
    return G.corpus_specs(i + 1, seed=seed)[i]


@pytest.mark.parametrize("entry", KG.load(), ids=lambda e: e["id"])
def test_known_gap_still_reproduces(entry, request):
    if entry.get("backend", "store") != KG.current_backend():
        pytest.skip(f"{entry['id']} is recorded on the {entry.get('backend', 'store')} backend")
    request.applymarker(pytest.mark.xfail(strict=True, reason=f"{entry['id']} ({entry['backlog']}): {entry['summary']}"))
    spec = _example_spec(entry["example"])
    rec, truth, vs = _violations(spec)
    hit = [v for v in vs if KG.matches(entry, v, rec.tags, truth.area)]
    assert not hit, f"known gap {entry['id']}: " + "; ".join(v.detail for v in hit)
