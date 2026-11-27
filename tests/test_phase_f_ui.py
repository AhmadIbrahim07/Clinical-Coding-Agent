"""
Phase F8 (front end): static checks for the reviewer UI requirements of FSD §11.
(Behaviour of the APIs behind them is tested in test_phase_f_worklist.py / _exports.py / _audit_sampling.py.)
"""
import re
from pathlib import Path

FRONT = Path(__file__).resolve().parents[1] / "frontend"
HTML = (FRONT / "index.html").read_text(encoding="utf-8")
JS = (FRONT / "app.js").read_text(encoding="utf-8")


def test_every_dialog_is_labelled_and_closable():
    dialogs = re.findall(r'<div class="modal-backdrop" id="(\w+)"([^>]*)>', HTML)
    assert len(dialogs) >= 6
    for mid, attrs in dialogs:
        assert 'role="dialog"' in attrs and 'aria-modal="true"' in attrs and f'aria-labelledby="{mid}Title"' in attrs
        assert f'id="{mid}Title"' in HTML
    assert HTML.count('class="modal-close"') == HTML.count('aria-label="Close" data-close=')


def test_inputs_have_labels_and_live_regions():
    for iid in ("documentInput", "patientId", "encounterId", "reviewComments"):
        assert f'<label for="{iid}"' in HTML
    assert 'aria-live="polite"' in HTML and 'class="skip-link"' in HTML


def test_worklist_code_edit_and_exports_are_wired():
    assert 'id="worklistBtn"' in HTML and 'data-queue="audit"' in HTML
    assert "/v1/documents?queue=" in JS and "/v1/audit-samples" in JS
    assert "/v1/codes/search" in JS and "modified_codes" in JS
    assert "export.csv" in JS and "/report" in JS
    assert ".hl7" in HTML and ".docx" in HTML


def test_keyboard_shortcuts_ignore_text_fields_and_confirm_approval():
    assert 'document.addEventListener("keydown", onKey)' in JS
    assert "inTextField(ev.target)" in JS and "confirm(" in JS
    assert 'id="helpModal"' in HTML


def test_role_based_ordering_exists():
    assert "ROLE_ORDER" in JS and all(r in JS for r in ("pharmacist:", "coder:", "doctor:"))


def test_still_no_unsafe_dom_apis():
    assert "innerHTML" not in JS and "outerHTML" not in JS and "insertAdjacentHTML" not in JS
    assert "eval(" not in JS and "new Function" not in JS
    assert not re.search(r"\son\w+=", HTML)
