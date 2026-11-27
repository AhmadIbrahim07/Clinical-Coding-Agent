"""
LLM provider abstraction.

Default is DISABLED: nothing is sent anywhere. Client decision 2026-11-25: no external AI on
PHI; self-hosted / open models only. So the only real provider is "self_hosted" (a model served
inside your own network, G2); any other provider name is refused.

Every call is temperature 0 and returns raw strings; callers parse JSON and validate it
against the closed vocabularies (rule 1). Providers get no tools (rule 9).
"""

import ipaddress
import itertools
import socket
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from src.config import settings


class LLMDisabled(RuntimeError):
    pass


class LLMError(RuntimeError):
    """The model server failed (HTTP error, timeout, malformed reply). Callers fall back to rules."""


class LLMProvider:
    name = "base"

    def complete(self, system: str, prompt: str, temperature: float = 0.0, n: int = 1,
                 json_schema: Optional[Dict[str, Any]] = None) -> List[str]:
        raise NotImplementedError


class DisabledProvider(LLMProvider):
    name = "disabled"

    def complete(self, *a, **k):
        raise LLMDisabled("LLM provider is disabled (LLM_PROVIDER=disabled)")


class FakeProvider(LLMProvider):
    """Deterministic provider for tests: returns the given responses in order (cycling)."""
    name = "fake"

    def __init__(self, responses: List[str]):
        self._it = itertools.cycle(responses or ["{}"])
        self.calls: List[Dict[str, Any]] = []

    def complete(self, system, prompt, temperature=0.0, n=1, json_schema=None):
        self.calls.append({"system": system, "prompt": prompt, "temperature": temperature, "n": n,
                           "json_schema": json_schema})
        return [next(self._it) for _ in range(n)]


_transport = None   # tests inject httpx.MockTransport

# Explicit allowlist: loopback, RFC 1918 and IPv6 unique-local. (ipaddress.is_private also covers
# documentation / reserved ranges, which are not "inside your network".)
_ALLOWED_NETS = [ipaddress.ip_network(n) for n in
                 ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7")]


def _private_host(url: str) -> bool:
    """True when every address the host resolves to is in _ALLOWED_NETS."""
    host = urlparse(url).hostname
    if not host:
        return False
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(host, None)}
    except socket.gaierror:
        return False
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not any(ip.version == net.version and ip in net for net in _ALLOWED_NETS):
            return False
    return bool(addrs)


class SelfHostedProvider(LLMProvider):
    """OpenAI-compatible chat completions on a model server inside your network (vLLM, Ollama,
    llama.cpp server, TGI). Temperature 0 by default, JSON-schema constrained, no tools."""
    name = "self_hosted"

    def __init__(self, base_url: str, model: str, api_key: Optional[str] = None, timeout: float = 120.0):
        self.base_url, self.model, self.api_key, self.timeout = base_url.rstrip("/"), model, api_key, timeout

    def _post(self, body: Dict[str, Any]) -> List[str]:
        import httpx
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            with httpx.Client(transport=_transport, timeout=self.timeout) as c:
                r = c.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
            if r.status_code != 200:
                raise LLMError(f"model server returned HTTP {r.status_code}")
            return [str(ch["message"]["content"]) for ch in r.json()["choices"]]
        except LLMError:
            raise
        except Exception as e:                      # timeout, connection, malformed JSON
            raise LLMError(type(e).__name__) from None

    def complete(self, system, prompt, temperature=0.0, n=1, json_schema=None):
        body: Dict[str, Any] = {"model": self.model, "temperature": temperature, "n": n,
                                "messages": [{"role": "system", "content": system},
                                             {"role": "user", "content": prompt}]}
        if json_schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "result", "schema": json_schema, "strict": True}}
        out: List[str] = []
        for _ in range(n):                          # servers that ignore n (Ollama) are asked again
            out += self._post(dict(body, n=n - len(out)))
            if len(out) >= n:
                break
        return out[:n]


def get_provider() -> LLMProvider:
    name = settings.LLM_PROVIDER
    if name == "disabled":
        return DisabledProvider()
    if name == "fake":
        return FakeProvider([])
    if name == "self_hosted":
        url, model = settings.LLM_SELF_HOSTED_URL, settings.LLM_SELF_HOSTED_MODEL
        if not url or not model:
            raise LLMDisabled("LLM_PROVIDER=self_hosted needs LLM_SELF_HOSTED_URL and LLM_SELF_HOSTED_MODEL")
        if not _private_host(url):
            raise LLMDisabled("LLM_SELF_HOSTED_URL must resolve to a loopback or private-network address "
                              "(document text must not leave your network)")
        return SelfHostedProvider(url, model, settings.LLM_SELF_HOSTED_API_KEY, settings.LLM_SELF_HOSTED_TIMEOUT_SECONDS)
    raise LLMDisabled(f"LLM provider '{name}' is not permitted: only self-hosted models may process documents "
                      "(client decision 2026-11-25).")


def llm_enabled() -> bool:
    return settings.LLM_PROVIDER != "disabled"
