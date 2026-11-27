"""
Phase G2: self-hosted LLM provider (client decision 2026-11-25: "self-hosted/open models only").

- Speaks the OpenAI-compatible chat-completions protocol that vLLM, Ollama, llama.cpp server and
  TGI all expose, so any open model (Llama, Qwen, Mistral, MedGemma ...) served inside the
  hospital network can be used without code changes.
- The endpoint must resolve to a loopback or private-network address; a public address is refused
  (document text must not leave the network).
- Temperature 0, JSON-schema constrained output, no tools. If the server returns fewer samples
  than requested (Ollama ignores n), it is asked again until n replies exist.
- Off by default; the existing callers fall back to the rule-based result on any error.
"""
import json

import httpx
import pytest

from src.config import settings
from src.llm import provider as P


@pytest.fixture
def llm(monkeypatch):
    calls = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        calls.append((str(request.url), body, dict(request.headers)))
        n = 1 if state["ignore_n"] else body.get("n", 1)
        return httpx.Response(200, json={"choices": [{"index": i, "message": {"role": "assistant",
                                                                              "content": '{"code": "I10"}'}}
                                                     for i in range(n)]})
    state = {"ignore_n": False, "calls": calls}
    monkeypatch.setattr(settings, "LLM_PROVIDER", "self_hosted")
    monkeypatch.setattr(settings, "LLM_SELF_HOSTED_URL", "http://127.0.0.1:8001/v1")
    monkeypatch.setattr(settings, "LLM_SELF_HOSTED_MODEL", "qwen2.5-7b-instruct")
    monkeypatch.setattr(P, "_transport", httpx.MockTransport(handler))
    return state


def test_request_shape(llm):
    out = P.get_provider().complete("sys", "user", temperature=0, n=3, json_schema={"type": "object"})
    assert out == ['{"code": "I10"}'] * 3
    url, body, headers = llm["calls"][0]
    assert url == "http://127.0.0.1:8001/v1/chat/completions"
    assert body["model"] == "qwen2.5-7b-instruct" and body["temperature"] == 0 and body["n"] == 3
    assert body["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "user"}]
    assert body["response_format"]["type"] == "json_schema"
    assert "tools" not in body and "tool_choice" not in body


def test_servers_that_ignore_n_are_asked_again(llm):
    llm["ignore_n"] = True
    assert len(P.get_provider().complete("s", "u", n=3)) == 3 and len(llm["calls"]) == 3


@pytest.mark.parametrize("url", ["http://8.8.8.8/v1", "https://203.0.113.10/v1", "http://[2001:4860::8888]/v1"])
def test_public_endpoints_are_refused(llm, monkeypatch, url):
    monkeypatch.setattr(settings, "LLM_SELF_HOSTED_URL", url)
    with pytest.raises(P.LLMDisabled, match="private"):
        P.get_provider()


@pytest.mark.parametrize("url", ["http://10.1.2.3:8000/v1", "http://192.168.1.20/v1", "http://localhost:11434/v1"])
def test_private_endpoints_are_accepted(llm, monkeypatch, url):
    monkeypatch.setattr(settings, "LLM_SELF_HOSTED_URL", url)
    assert P.get_provider().name == "self_hosted"


def test_missing_url_or_model_is_refused(llm, monkeypatch):
    monkeypatch.setattr(settings, "LLM_SELF_HOSTED_URL", None)
    with pytest.raises(P.LLMDisabled):
        P.get_provider()


def test_server_error_raises_and_selector_falls_back(llm, monkeypatch):
    monkeypatch.setattr(P, "_transport", httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(P.LLMError):
        P.get_provider().complete("s", "u")
    monkeypatch.setattr(settings, "LLM_CODE_SELECTOR", True)
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    r = ClinicalPipelineOrchestrator().process_document("Diagnosis: Essential hypertension")
    assert r.diagnoses and r.diagnoses[0].codes                     # deterministic result stands
