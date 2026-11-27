"""
Links extracted evidence spans (character offsets into the OCR text) back to page + bounding
box, and marks diagnoses / medications whose evidence contains a flagged OCR token (E1, FR-202).
"""
from typing import Iterable, List, Optional

from src.schemas.canonical import EvidenceSpan, PipelineResult


def _covering(tokens: List, span: EvidenceSpan) -> List:
    return [t for t in tokens if t.start < span.end and t.end > span.start]


def _link(span: EvidenceSpan, tokens: List) -> bool:
    """Sets span.page / span.bbox. Returns True when a covering token is flagged."""
    cov = _covering(tokens, span)
    if not cov:
        return False
    pages = {t.page for t in cov}
    span.page = min(pages)
    same = [t for t in cov if t.page == span.page and t.bbox]    # vision-LLM-only words have no box
    if same:
        span.bbox = [min(t.bbox[0] for t in same), min(t.bbox[1] for t in same),
                     max(t.bbox[2] for t in same), max(t.bbox[3] for t in same)]
    return any(t.flags for t in cov)


def link_ocr_evidence(result: PipelineResult, tokens: Optional[Iterable]) -> None:
    tokens = sorted(tokens or [], key=lambda t: t.start)
    if not tokens:
        return
    vision = any(str(t.source).startswith("vision_llm") for t in tokens)
    if vision and "vision_llm_transcription_verify" not in result.review_flags:
        # Transcribed by an external vision model: a human always verifies against the image.
        result.review_flags.append("vision_llm_transcription_verify")
    for d in result.diagnoses:
        flagged = False
        for ev in d.evidence:
            flagged |= _link(ev, tokens)
        for c in d.codes + d.additional_codes:
            for ev in c.evidence_spans:
                _link(ev, tokens)
        if flagged and "ocr_uncertain_token" not in d.rule_flags:
            d.rule_flags.append("ocr_uncertain_token")
    for m in result.medications:
        flagged = False
        for ev in m.evidence:
            flagged |= _link(ev, tokens)
        if flagged and "ocr_uncertain_token" not in m.parse_flags:
            m.parse_flags.append("ocr_uncertain_token")
    for ev in result.excluded_text_spans:
        _link(ev, tokens)
