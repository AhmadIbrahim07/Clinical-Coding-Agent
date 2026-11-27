"""
D4: reviewer UI safety checks (static).

- Document-derived data is rendered with textContent / DOM nodes only (no innerHTML family, no eval).
- No inline event handlers or inline scripts: the CSP is `script-src 'self'`, which blocks them.
- No external assets (fonts/CDNs): nothing about the session leaves the deployment.
- Missing frequency is shown as "not written", never a silent default (rule: abstain over guess).
- Login screen + bearer token; per-alert BRU-4 override controls; excluded spans shown.
"""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import app

FRONT = Path(__file__).resolve().parents[1] / "frontend"
JS = (FRONT / "app.js").read_text(encoding="utf-8")
HTML = (FRONT / "index.html").read_text(encoding="utf-8")


def test_no_html_injection_sinks_or_eval():
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert sink not in JS, sink


def test_no_inline_handlers_or_inline_scripts():
    assert not re.search(r"\son[a-z]+\s*=", HTML, re.I), "inline on* handler (blocked by CSP)"
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", HTML, re.S | re.I)
    assert scripts and all("src=" in attrs and not body.strip() for attrs, body in scripts)


def test_no_external_assets():
    assert not re.search(r"(?:href|src)\s*=\s*\"https?://", HTML)
    assert "fonts.googleapis" not in HTML and "https://" not in JS


def test_no_silent_frequency_default():
    assert "|| 'Daily'" not in JS and '|| "Daily"' not in JS
    assert "not written" in JS


def test_login_bearer_and_per_alert_override_ui():
    assert 'id="loginForm"' in HTML and 'type="password"' in HTML and 'id="loginOtp"' in HTML
    assert "Authorization" in JS and "sessionStorage" in JS and "/v1/auth/me" in JS
    assert "override_reasons" in JS and "data-alert-id" in JS
    assert "excluded_text_spans" in JS and "/status" in JS


def test_ui_served_with_csp():
    r = TestClient(app).get("/ui/")
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
