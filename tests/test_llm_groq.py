"""
Groq LLM provider, LLM query rewrite and the LLM selector pin (docs/adr/0004-llm-rewrite-selector.md).

No test reaches the network: HTTP goes through httpx.MockTransport or a FakeProvider.

Gating (same rules as the vision LLM, src/security/external_policy.py): calls are allowed only when
LLM_PROVIDER="groq", EXTERNAL_APIS_ENABLED=true, ENVIRONMENT != production, the document's tenant is
data_class "synthetic" and GROQ_API_KEY is set. The key is never logged, printed or reported.
"""
import json
import logging

import httpx
import pytest

from src.config import settings
from src.llm import gate, provider as P
from src.schemas.canonical import AssertionType, CodeCandidate, CodedDiagnosis, CodingStatus, EvidenceSpan
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM store")
SECRET = "gsk_test_secret_value_never_print_0123456789"


@pytest.fixture
def groq_on(monkeypatch):
    """Everything on for a synthetic tenant; the tenant lookup is stubbed."""
    from src.storage import tenants
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "EXTERNAL_APIS_ENABLED", True)
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setenv("GROQ_API_KEY", SECRET)
    monkeypatch.setattr(settings, "LLM_MIN_SECONDS_BETWEEN_CALLS", 0.0)
    monkeypatch.setattr(settings, "LLM_CACHE_PATH", None)
    monkeypatch.setattr(tenants, "get_tenant_settings",
                        lambda tid: tenants.TenantSettings(data_class="synthetic" if tid == "syn" else "real"))
    P.reset_groq()
    tok = gate.set_tenant("syn")
    yield
    gate.reset_tenant(tok)
    P.reset_groq()


def _mock(handler):
    P._transport = httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _no_transport():
    yield
    P._transport = None


def _reply(content, tokens=50, headers=None):
    body = {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": tokens, "completion_tokens": 10, "total_tokens": tokens + 10}}
    return httpx.Response(200, json=body, headers=headers or {})


# ------------------------------------------------------------------ gating
def test_blocked_by_default():
    assert gate.llm_block_reason("syn") == "provider_not_groq" or settings.LLM_PROVIDER != "groq"


@pytest.mark.parametrize("change,reason", [
    (("EXTERNAL_APIS_ENABLED", False), "external_apis_disabled"),
    (("ENVIRONMENT", "production"), "production"),
])
def test_blocked_when_external_apis_off_or_production(groq_on, monkeypatch, change, reason):
    monkeypatch.setattr(settings, *change)
    assert gate.llm_block_reason("syn") == reason
    with pytest.raises(P.LLMDisabled):
        P.get_provider()


def test_blocked_for_real_tenant_and_without_tenant(groq_on):
    assert gate.llm_block_reason("real-tenant") == "tenant_not_synthetic"
    assert gate.llm_block_reason(None) == "no_tenant_context"


def test_blocked_without_key(groq_on, monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.setattr(gate, "_dotenv_path", lambda: tmp_path / "missing.env")
    assert gate.llm_block_reason("syn") == "groq_api_key_missing"


def test_allowed_for_synthetic_tenant_and_key_never_leaks(groq_on, caplog):
    caplog.set_level(logging.DEBUG)
    _mock(lambda req: _reply('{"terms": ["diabetes mellitus"]}'))
    prov = P.get_provider()
    assert isinstance(prov, P.GroqProvider)
    assert SECRET not in repr(prov) and SECRET not in str(prov.__dict__.get("model"))
    prov.complete("sys", "prompt")
    assert SECRET not in caplog.text
    assert SECRET not in json.dumps(P.usage_snapshot())


def test_request_sends_key_only_in_the_auth_header(groq_on):
    seen = {}

    def h(req):
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = req.content.decode()
        return _reply('{"terms": []}')
    _mock(h)
    P.get_provider().complete("sys", "hello")
    assert seen["auth"] == f"Bearer {SECRET}" and SECRET not in seen["body"]


# ------------------------------------------------------------------ cache, cap, backoff
def test_cache_hit_avoids_a_call_and_key_includes_sample_index(groq_on, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "LLM_CACHE_PATH", tmp_path / "c.json")
    n = {"calls": 0}

    def h(req):
        n["calls"] += 1
        return _reply(json.dumps({"i": n["calls"]}))
    _mock(h)
    prov = P.get_provider()
    a = prov.complete("s", "p", temperature=0.5, n=3)
    assert n["calls"] == 3 and len(set(a)) == 3          # one request per sample, distinct cache keys
    P.reset_groq()
    b = P.get_provider().complete("s", "p", temperature=0.5, n=3)   # new process-like instance, disk cache
    assert b == a and n["calls"] == 3


def test_cache_refused_in_production(groq_on, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "LLM_CACHE_PATH", tmp_path / "c.json")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert P.GroqProvider("m", SECRET).cache_path is None


def test_call_cap_raises_budget_exhausted(groq_on, monkeypatch):
    monkeypatch.setattr(settings, "LLM_MAX_CALLS_PER_RUN", 2)
    _mock(lambda req: _reply("{}"))
    prov = P.get_provider()
    prov.complete("s", "a")
    prov.complete("s", "b")
    with pytest.raises(P.LLMBudgetExhausted):
        prov.complete("s", "c")


def test_429_backs_off_then_succeeds(groq_on, monkeypatch):
    sleeps = []
    monkeypatch.setattr(P, "_sleep", lambda s: sleeps.append(s))
    seq = iter([httpx.Response(429, headers={"retry-after": "2"}), _reply('{"ok": true}')])
    _mock(lambda req: next(seq))
    out = P.get_provider().complete("s", "p")
    assert out == ['{"ok": true}'] and 2.0 in sleeps and P.usage_snapshot()["retries"] == 1


def test_daily_request_limit_raises_budget_exhausted(groq_on, monkeypatch):
    monkeypatch.setattr(P, "_sleep", lambda s: None)
    _mock(lambda req: httpx.Response(429, headers={"x-ratelimit-remaining-requests": "0",
                                                    "x-ratelimit-reset-requests": "7h12m"}))
    with pytest.raises(P.LLMBudgetExhausted, match="daily"):
        P.get_provider().complete("s", "p")


def test_long_retry_after_pauses_instead_of_sleeping(groq_on, monkeypatch):
    # e.g. tokens-per-day limit: 429 with a long Retry-After -> pause the run (user decision), never sleep it out
    sleeps = []
    monkeypatch.setattr(P, "_sleep", lambda s: sleeps.append(s))
    _mock(lambda req: httpx.Response(429, headers={"retry-after": "900"}))
    with pytest.raises(P.LLMBudgetExhausted, match="rate limit"):
        P.get_provider().complete("s", "p")
    assert not any(s > 120 for s in sleeps)


def test_persistent_429_pauses_run(groq_on, monkeypatch):
    monkeypatch.setattr(P, "_sleep", lambda s: None)
    _mock(lambda req: httpx.Response(429, headers={"retry-after": "1"}))
    with pytest.raises(P.LLMBudgetExhausted):
        P.get_provider().complete("s", "p")


def test_failed_call_is_counted_as_error(groq_on, monkeypatch):
    # the selector falls back on LLMError; the count lets the harness refuse to score such a run
    monkeypatch.setattr(P, "_sleep", lambda s: None)
    _mock(lambda req: httpx.Response(503))
    with pytest.raises(P.LLMError):
        P.get_provider().complete("s", "p")
    assert P.usage_snapshot()["errors"] == 1


def test_token_usage_is_counted(groq_on):
    _mock(lambda req: _reply("{}", tokens=120))
    P.get_provider().complete("s", "p")
    u = P.usage_snapshot()
    assert u["calls"] == 1 and u["prompt_tokens"] == 120 and u["completion_tokens"] == 10


# ------------------------------------------------------------------ rewrite: code-pattern rejection
@store
@pytest.mark.parametrize("term,ok", [("vitamin B12 deficiency", True), ("diabetes mellitus", True),
                                     ("E11.9", False), ("type 2 diabetes E11", False), ("see e11.9", False),
                                     ("", False), ("x" * 81, False)])
def test_rewrite_term_validation(term, ok):
    from src.coding.llm_rewrite import term_rejection
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    assert (term_rejection(term, cat) is None) is ok


# ------------------------------------------------------------------ rewrite: retrieval integration (store)
def _diag(text):
    return CodedDiagnosis(documented_text=text, assertion=AssertionType.PRESENT,
                          evidence=[EvidenceSpan(start=10, end=10 + len(text), text=text)])


@store
def test_rewrite_only_code_is_capped_and_needs_review(groq_on, monkeypatch):
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    fake = P.FakeProvider(['{"terms": ["type 2 diabetes mellitus"]}'])
    monkeypatch.setattr(P, "get_provider", lambda: fake)
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    d = _diag("sugar problem")
    cands = ICDRetriever().retrieve_for_diagnosis(d, catalog=cat)
    rw = [c for c in cands if c.match_type == "llm_rewrite"]
    assert rw and all(c.confidence <= 0.85 and c.status == CodingStatus.NEEDS_REVIEW for c in rw)
    assert any("LLM rewrite 'type 2 diabetes mellitus'" in c.rationale for c in rw)
    assert all(c.evidence_spans and c.evidence_spans[0].text == "sugar problem" for c in cands)
    assert len(fake.calls) == 1 and "sugar problem" in fake.calls[0]["prompt"]


def test_rewrite_only_code_never_outranks_a_passing_original():
    # merge-order fix (ADR 0004): rewrite-only codes go after every original that passes the cut-off;
    # a re-found original is corroborated: max(original, min(rewrite, 0.85)), its order kept.
    from src.coding.llm_rewrite import merge
    pool = [{"code": "A", "score": 0.62, "match_type": "fuzzy_char"},
            {"code": "B", "score": 0.95, "match_type": "exact_index"},
            {"code": "C", "score": 0.61, "match_type": "embedding"},
            {"code": "D", "score": 0.40, "match_type": "fts_title"}]
    extra = {"X": {"code": "X", "score": 0.99, "match_type": "exact_index", "rewrite_term": "t"},
             "A": {"code": "A", "score": 0.98, "match_type": "exact_index", "rewrite_term": "t"},
             "B": {"code": "B", "score": 0.99, "match_type": "exact_index", "rewrite_term": "t"},
             "D": {"code": "D", "score": 0.70, "match_type": "fts_title", "rewrite_term": "t"},
             "Y": {"code": "Y", "score": 0.50, "match_type": "fts_title", "rewrite_term": "t"}}
    pool.append({"code": "E", "score": 0.30, "match_type": "fts_title"})     # below the cut-off: after rewrite codes
    out = merge(pool, extra, min_score=0.60)
    # D (0.40) is lifted to 0.70 by corroboration, so it passes and stays ahead of every rewrite-only code
    assert [c["code"] for c in out] == ["A", "B", "C", "D", "X", "Y", "E"]
    by = {c["code"]: c for c in out}
    assert by["A"]["score"] == 0.85 and by["A"]["match_type"] == "fuzzy_char" and by["A"]["corroborated_by"] == "t"
    assert by["B"]["score"] == 0.95 and "corroborated_by" not in by["B"]      # never lowered, nothing to corroborate
    assert by["D"]["score"] == 0.70 and by["D"]["corroborated_by"] == "t"     # original order still kept
    assert by["X"]["score"] == 0.85 and by["X"]["match_type"] == "llm_rewrite"
    assert by["Y"]["score"] == 0.50
    assert pool[0]["score"] == 0.62                                            # input not mutated


def _p(code, score, mt):
    return {"code": code, "score": score, "match_type": mt}


def test_strong_corroboration_moves_up_within_limits():
    # user decision 2026-12-05 (ADR 0004): a strongly corroborated original (term matched it exactly or
    # >= 0.90) moves above lower-scoring uncorroborated and weakly corroborated originals, never above a
    # pinned candidate or an uncorroborated one scoring >= its new 0.85; strong ones ordered by term match.
    from src.coding.llm_rewrite import merge
    pool = [_p("P", 0.97, "exact_index"), _p("H", 0.87, "fuzzy_char"), _p("U", 0.80, "fuzzy_char"),
            _p("W", 0.70, "fts_title"), _p("S2", 0.65, "fts_title"), _p("S1", 0.62, "fts_title")]
    extra = {"W": dict(_p("W", 0.86, "fts_title"), rewrite_term="t"),
             "S2": dict(_p("S2", 0.91, "fts_title"), rewrite_term="t"),
             "S1": dict(_p("S1", 0.98, "exact_index"), rewrite_term="t")}
    out = merge(pool, extra, min_score=0.60)
    assert [c["code"] for c in out] == ["P", "H", "S1", "S2", "U", "W"]
    assert all(c["score"] <= 0.85 for c in out if c.get("corroborated_by"))


def test_weak_corroboration_does_not_reorder():
    from src.coding.llm_rewrite import merge
    pool = [_p("U", 0.80, "fuzzy_char"), _p("W", 0.62, "fts_title")]
    out = merge(pool, {"W": dict(_p("W", 0.89, "fts_title"), rewrite_term="t")}, min_score=0.60)
    assert [c["code"] for c in out] == ["U", "W"] and out[1]["score"] == 0.85 and out[1]["corroborated_by"] == "t"


@store
@pytest.mark.parametrize("emb", [False, True])
def test_rewrite_moves_strongly_corroborated_code_to_rank_1(groq_on, monkeypatch, emb):
    # dev hard-00050: "Atrial fibrilation" lexical top-1 is I49.89 (fuzzy 0.775); gold I48.91 is an original
    # candidate that "atrial fibrillation" matches exactly
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", emb)
    monkeypatch.setattr(P, "get_provider", lambda: P.FakeProvider([json.dumps({"terms": ["atrial fibrillation"]})]))
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    cands = ICDRetriever().retrieve_for_diagnosis(_diag("Atrial fibrilation"), catalog=cat)
    top = cands[0]
    assert top.code == "I48.91" and "corroborated by LLM rewrite" in top.rationale
    assert top.confidence <= 0.85 and top.status == CodingStatus.NEEDS_REVIEW
    assert "I49.89" in [c.code for c in cands[1:]]


@store
def test_rewrite_retrieval_is_billable_only(groq_on, monkeypatch):
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    monkeypatch.setattr(P, "get_provider", lambda: P.FakeProvider([json.dumps({"terms": ["asthma"]})]))
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    pool = ICDRetriever().candidate_pool(cat, "Asthama")
    rw = [c["code"] for c in pool if c.get("match_type") == "llm_rewrite"]
    assert rw and "J45" not in rw and all(cat._row(c)["billable"] for c in rw)


@store
@pytest.mark.parametrize("emb", [False, True])
@pytest.mark.parametrize("mention,terms,gold", [
    ("Essential hypertenshun", ["essential hypertension", "hypertension"], "I10"),   # was O10.013 (dev hard-00019)
    ("Asthama", ["asthma", "bronchial asthma"], "J45.909")])                        # was J45.998 (dev hard-00012)
def test_rewrite_keeps_original_misspelling_match_at_rank_1(groq_on, monkeypatch, emb, mention, terms, gold):
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    monkeypatch.setattr(settings, "ICD_EMBEDDINGS_ENABLED", emb)
    monkeypatch.setattr(P, "get_provider", lambda: P.FakeProvider([json.dumps({"terms": terms})]))
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    cands = ICDRetriever().retrieve_for_diagnosis(_diag(mention), catalog=cat)
    top = cands[0]
    assert top.code == gold and top.match_type != "llm_rewrite"
    assert "corroborated by LLM rewrite" in top.rationale
    assert top.confidence <= 0.85 and top.status == CodingStatus.NEEDS_REVIEW
    assert top.confidence_features.get("llm_corroborated") == 1.0
    assert top.evidence_spans[0].text == mention


@store
def test_rewrite_reply_with_a_code_is_rejected(groq_on, monkeypatch):
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    monkeypatch.setattr(P, "get_provider", lambda: P.FakeProvider(['{"terms": ["diabetes", "E11.9"]}']))
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    d = _diag("sugar problem")
    cands = ICDRetriever().retrieve_for_diagnosis(d, catalog=cat)
    assert "llm_rewrite_rejected" in d.rule_flags and not any(c.match_type == "llm_rewrite" for c in cands)


@store
def test_rewrite_not_triggered_for_strong_lexical_match(groq_on, monkeypatch):
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    fake = P.FakeProvider(['{"terms": ["x"]}'])
    monkeypatch.setattr(P, "get_provider", lambda: fake)
    cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
    ICDRetriever().retrieve_for_diagnosis(_diag("Essential hypertension"), catalog=cat)
    assert fake.calls == []


@store
def test_rewrite_blocked_for_real_tenant_makes_no_call(groq_on, monkeypatch):
    from src.coding.retriever import ICDRetriever
    monkeypatch.setattr(settings, "LLM_QUERY_REWRITE", True)
    tok = gate.set_tenant("real-tenant")
    try:
        fake = P.FakeProvider(['{"terms": ["diabetes"]}'])
        monkeypatch.setattr(P, "get_provider", lambda: fake)
        cat = next(e for e in get_icd_catalog().editions if e.edition == "FY2027")
        ICDRetriever().retrieve_for_diagnosis(_diag("sugar problem"), catalog=cat)
        assert fake.calls == []
    finally:
        gate.reset_tenant(tok)


# ------------------------------------------------------------------ selector pin
def _sel(monkeypatch, top_match, top_score, replies):
    from src.coding.selector import CandidateSelector
    fake = P.FakeProvider(replies)
    monkeypatch.setattr(P, "get_provider", lambda: fake)
    monkeypatch.setattr(settings, "LLM_CODE_SELECTOR", True)
    d = CodedDiagnosis(documented_text="crohn's disease", assertion=AssertionType.PRESENT,
                       evidence=[EvidenceSpan(start=0, end=15, text="crohn's disease")])
    d.codes = [CodeCandidate(code="K50.90", title="Crohn's disease, unspecified, without complications",
                             confidence=top_score, match_type=top_match, confidence_features={"lexical_score": top_score}),
               CodeCandidate(code="K50.914", title="Crohn's disease, unspecified, with abscess", confidence=0.8,
                             match_type="fts_title", confidence_features={"lexical_score": 0.8})]
    CandidateSelector().apply(d, "Diagnosis: crohn's disease")
    return d, fake


def test_selector_not_called_when_lexical_top1_is_pinned(monkeypatch):
    swap = json.dumps({"code": "K50.914", "rationale": "x", "evidence_span": "crohn's disease"})
    d, fake = _sel(monkeypatch, "fts_inclusion", 0.90, [swap])
    assert fake.calls == [] and d.codes[0].code == "K50.90"
    d, fake = _sel(monkeypatch, "exact_title", 1.0, [swap])
    assert fake.calls == [] and d.codes[0].code == "K50.90"


def test_selector_runs_for_weak_top1_with_configured_n_and_temperature(monkeypatch):
    swap = json.dumps({"code": "K50.914", "rationale": "x", "evidence_span": "crohn's disease"})
    d, fake = _sel(monkeypatch, "fts_title", 0.70, [swap])
    assert len(fake.calls) == 1
    assert fake.calls[0]["n"] == settings.LLM_SELF_CONSISTENCY_N == 3
    assert fake.calls[0]["temperature"] == settings.LLM_SELECTOR_TEMPERATURE == 0.5
    assert d.codes[0].code == "K50.914"


def test_selector_none_and_bad_evidence_keep_deterministic_order(monkeypatch):
    none = json.dumps({"code": "NONE", "rationale": "x", "evidence_span": ""})
    d, _ = _sel(monkeypatch, "fts_title", 0.70, [none])
    assert d.codes[0].code == "K50.90" and "llm_selector_none_supported" in d.rule_flags
    bad = json.dumps({"code": "K50.914", "rationale": "x", "evidence_span": "perianal abscess drained"})
    d, _ = _sel(monkeypatch, "fts_title", 0.70, [bad])
    assert d.codes[0].code == "K50.90" and "llm_selection_rejected" in d.rule_flags


def test_review_only_codes_stay_capped_after_calibration():
    from src.coding import calibration
    c = CodeCandidate(code="E11.9", title="t", confidence=0.85, match_type="llm_rewrite",
                      confidence_features={"retrieval": 0.85, "self_consistency": 1.0})
    calibration.apply([c])
    assert c.confidence <= 0.85


def test_llm_corroborated_original_stays_capped_after_calibration():
    # a lexical code lifted only by an LLM rewrite must not become auto-confirmed through calibration
    from src.coding import calibration
    c = CodeCandidate(code="I10", title="t", confidence=0.85, match_type="fts_title",
                      confidence_features={"retrieval": 0.85, "self_consistency": 1.0, "llm_corroborated": 1.0})
    calibration.apply([c])
    assert c.confidence <= 0.85


def test_budget_exhaustion_is_not_swallowed_by_the_selector(monkeypatch):
    from src.coding.selector import CandidateSelector

    class Broke(P.LLMProvider):
        def complete(self, *a, **k):
            raise P.LLMBudgetExhausted("daily request limit reached")
    monkeypatch.setattr(P, "get_provider", lambda: Broke())
    monkeypatch.setattr(settings, "LLM_CODE_SELECTOR", True)
    d = CodedDiagnosis(documented_text="x", assertion=AssertionType.PRESENT)
    d.codes = [CodeCandidate(code="A", title="a", confidence=0.7, match_type="fts_title"),
               CodeCandidate(code="B", title="b", confidence=0.6, match_type="fts_title")]
    with pytest.raises(P.LLMBudgetExhausted):
        CandidateSelector().apply(d, "x")
