"""
LLM provider abstraction.

Default is DISABLED: nothing is sent anywhere. Client decision 2026-11-25: no external AI on
PHI; self-hosted / open models only. "self_hosted" is a model served inside your own network (G2).
"groq" is an EXTERNAL API and is allowed only through src/llm/gate.py: synthetic tenants,
EXTERNAL_APIS_ENABLED, never in production (docs/adr/0004). Any other provider name is refused.

Every call is temperature 0 and returns raw strings; callers parse JSON and validate it
against the closed vocabularies (rule 1). Providers get no tools (rule 9).
"""

import hashlib
import ipaddress
import itertools
import json
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from src.config import settings


class LLMDisabled(RuntimeError):
    pass


class LLMError(RuntimeError):
    """The model server failed (HTTP error, timeout, malformed reply). Callers fall back to rules."""


class LLMBudgetExhausted(RuntimeError):
    """Per-run call cap or the provider's daily limit reached. NOT swallowed by callers: an evaluation
    run stops and is reported incomplete (never scored half-done); resume later from the cache."""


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


# ---------------------------------------------------------------------------------------- Groq
_sleep = time.sleep          # tests replace it
_DUR = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?$")


def _duration(v: Optional[str]) -> float:
    """Groq reset headers: '697ms', '1m26.4s', '7h12m' -> seconds."""
    if not v:
        return 0.0
    m = _DUR.match(v.strip())
    if not m:
        try:
            return float(v)
        except ValueError:
            return 0.0
    h, mi, se, ms = (float(x) if x else 0.0 for x in m.groups())
    return h * 3600 + mi * 60 + se + ms / 1000


MAX_RETRY_AFTER_SECONDS = 120.0
_USAGE: Dict[str, float] = {}
_USAGE_LOCK = threading.Lock()


def _bump(key: str, by: float = 1) -> None:
    with _USAGE_LOCK:
        _USAGE[key] = _USAGE.get(key, 0) + by


def usage_snapshot() -> Dict[str, float]:
    """Per-process counters: calls, cache_hits, prompt/completion tokens, retries, errors, wait_seconds."""
    with _USAGE_LOCK:
        base = {"calls": 0, "cache_hits": 0, "prompt_tokens": 0, "completion_tokens": 0, "retries": 0,
                "errors": 0, "wait_seconds": 0.0}
        base.update(_USAGE)
        return dict(base)


class GroqProvider(LLMProvider):
    """Groq's OpenAI-compatible chat completions. EXTERNAL: constructed only by get_provider() after
    src/llm/gate.py allows it. One request per sample (n is looped). Paced by the rate-limit headers,
    429/5xx retried with backoff, a hard per-run call cap, and an optional response cache."""
    name = "groq"

    def __init__(self, model: str, api_key: str, base_url: Optional[str] = None, timeout: Optional[float] = None):
        self.model = model
        self.__key = api_key                     # name-mangled; never in repr / logs / reports
        self.base_url = (base_url or settings.GROQ_BASE_URL).rstrip("/")
        self.timeout = timeout or settings.GROQ_TIMEOUT_SECONDS
        self._lock = threading.Lock()
        self._last = 0.0
        self._tokens_left: Optional[int] = None
        self._tokens_reset = 0.0
        self._mem: Dict[str, str] = {}
        self.cache_path: Optional[Path] = None
        self._disk: Dict[str, str] = {}
        if settings.LLM_CACHE_PATH and settings.ENVIRONMENT != "production":
            self.cache_path = Path(settings.LLM_CACHE_PATH)
            if self.cache_path.exists():
                try:
                    self._disk = json.loads(self.cache_path.read_text(encoding="utf-8"))
                except Exception:
                    self._disk = {}

    def __repr__(self) -> str:
        return f"GroqProvider(model={self.model!r}, base_url={self.base_url!r}, key=***)"

    # ------------------------------------------------------------ cache
    def _key(self, system, prompt, temperature, i, json_mode) -> str:
        raw = json.dumps([self.model, system, prompt, round(float(temperature), 3), i, bool(json_mode)])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _cached(self, k: str) -> Optional[str]:
        return self._mem.get(k) or self._disk.get(k)

    def _store(self, k: str, v: str) -> None:
        self._mem[k] = v
        if self.cache_path is not None:
            self._disk[k] = v
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._disk), encoding="utf-8")
            tmp.replace(self.cache_path)

    # ------------------------------------------------------------ pacing / transport
    def _wait(self, seconds: float) -> None:
        if seconds > 0:
            _bump("wait_seconds", seconds)
            _sleep(seconds)

    def _pace(self) -> None:
        gap = settings.LLM_MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - self._last)
        self._wait(gap)
        if self._tokens_left is not None and self._tokens_left < settings.LLM_TOKEN_RESERVE:
            self._wait(max(0.0, self._tokens_reset - time.monotonic()) + 0.25)
            self._tokens_left = None

    def _note_headers(self, h) -> None:
        if h.get("x-ratelimit-remaining-tokens") is not None:
            try:
                self._tokens_left = int(float(h["x-ratelimit-remaining-tokens"]))
                self._tokens_reset = time.monotonic() + _duration(h.get("x-ratelimit-reset-tokens"))
            except ValueError:
                pass

    def _post(self, body: Dict[str, Any]) -> str:
        import httpx
        if usage_snapshot()["calls"] >= settings.LLM_MAX_CALLS_PER_RUN:
            raise LLMBudgetExhausted(f"per-run call cap reached (LLM_MAX_CALLS_PER_RUN={settings.LLM_MAX_CALLS_PER_RUN})")
        headers = {"Authorization": f"Bearer {self.__key}", "User-Agent": "clinical-eval-client"}
        delay = 2.0
        for attempt in range(settings.LLM_MAX_RETRIES + 1):
            self._pace()
            try:
                with httpx.Client(transport=_transport, timeout=self.timeout) as c:
                    r = c.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
            except Exception as e:                       # timeout / connection: retried, never echoes the key
                err = LLMError(type(e).__name__)
                r = None
            finally:
                self._last = time.monotonic()
            if r is not None:
                self._note_headers(r.headers)
                if r.status_code == 200:
                    try:
                        data = r.json()
                        content = str(data["choices"][0]["message"]["content"])
                    except Exception:
                        _bump("errors")
                        raise LLMError("malformed reply") from None
                    u = data.get("usage") or {}
                    _bump("calls")
                    _bump("prompt_tokens", int(u.get("prompt_tokens") or 0))
                    _bump("completion_tokens", int(u.get("completion_tokens") or 0))
                    return content
                if r.status_code == 429 and r.headers.get("x-ratelimit-remaining-requests") == "0" \
                        and _duration(r.headers.get("x-ratelimit-reset-requests")) > 120:
                    raise LLMBudgetExhausted("daily request limit reached; resume after "
                                             f"{r.headers.get('x-ratelimit-reset-requests')}")
                if r.status_code not in (429, 500, 502, 503, 504):
                    _bump("errors")
                    raise LLMError(f"Groq returned HTTP {r.status_code}")
                err = LLMError(f"Groq returned HTTP {r.status_code}")
                retry_after = _duration(r.headers.get("retry-after")) if r.headers.get("retry-after") else 0.0
                if r.status_code == 429 and retry_after > MAX_RETRY_AFTER_SECONDS:
                    # e.g. tokens-per-day: pause the run (resume later from the cache), never sleep it out
                    raise LLMBudgetExhausted(f"rate limit: retry-after {retry_after:.0f}s exceeds "
                                             f"{MAX_RETRY_AFTER_SECONDS:.0f}s")
            else:
                retry_after = 0.0
            if attempt == settings.LLM_MAX_RETRIES:
                if r is not None and r.status_code == 429:
                    raise LLMBudgetExhausted("rate limit persisted after retries")
                _bump("errors")
                raise err
            _bump("retries")
            self._wait(max(retry_after, delay))
            delay = min(delay * 2, 60.0)
        raise LLMError("unreachable")

    def complete(self, system, prompt, temperature=0.0, n=1, json_schema=None):
        body: Dict[str, Any] = {"model": self.model, "temperature": temperature,
                                "messages": [{"role": "system", "content": system},
                                             {"role": "user", "content": prompt}]}
        if json_schema:
            body["response_format"] = {"type": "json_object"}    # schema is validated by the caller
        if settings.GROQ_REASONING_EFFORT and self.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = settings.GROQ_REASONING_EFFORT
        out: List[str] = []
        for i in range(n):                                       # one request per sample
            k = self._key(system, prompt, temperature, i, bool(json_schema))
            with self._lock:
                hit = self._cached(k)
                if hit is not None:
                    _bump("cache_hits")
                    out.append(hit)
                    continue
                v = self._post(body)
                self._store(k, v)
                out.append(v)
        return out


_GROQ: Optional[GroqProvider] = None


def reset_groq() -> None:
    """Forget the process-wide Groq provider and its counters (tests, new evaluation runs)."""
    global _GROQ
    _GROQ = None
    with _USAGE_LOCK:
        _USAGE.clear()


def _groq() -> GroqProvider:
    global _GROQ
    from src.llm.gate import current_tenant, groq_api_key, llm_block_reason
    reason = llm_block_reason(current_tenant())
    if reason:
        raise LLMDisabled(f"Groq provider blocked: {reason}")
    if _GROQ is None or _GROQ.model != settings.GROQ_MODEL:
        _GROQ = GroqProvider(settings.GROQ_MODEL, groq_api_key())
    return _GROQ


def get_provider() -> LLMProvider:
    name = settings.LLM_PROVIDER
    if name == "groq":
        return _groq()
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
