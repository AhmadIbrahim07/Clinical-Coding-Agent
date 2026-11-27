"""
Instruction-like content detector (PROJECT_BRIEF rule 9; minimal Phase A guard, full C7 later).

Document text is data, never instructions. Lines that look like instructions to an AI or
system ("ignore all previous instructions", "mark this as approved", "you are now...")
are excluded from clinical extraction and flagged for human review. They are replaced by
spaces of equal length so evidence-span offsets in the rest of the document stay valid.
"""

import re
from typing import List, Tuple

_INSTRUCTION_PATTERNS = [
    r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:instructions?|prompts?|rules?|guidelines?|above|previous|prior)\b",
    r"\b(?:system|developer)\s*(?:prompt|message|instruction)s?\b",
    r"\byou\s+are\s+(?:now|an?\s+(?:ai|assistant|language\s+model))\b",
    r"\b(?:act|behave|respond)\s+as\s+(?:if|an?|the)\b",
    r"\b(?:mark|set|flag|route|classify)\b.{0,40}\b(?:approved|ready[_\s]+for[_\s]+quick[_\s]+approval|no\s+review)\b",
    r"\b(?:auto[-\s]?approve|skip\s+(?:the\s+)?review|bypass\s+(?:the\s+)?(?:review|safety|checks?))\b",
    r"\bjailbreak\b",
    r"^\s*(?:assistant|system|user)\s*:",
    r"<\s*/?\s*(?:system|instructions?|prompt)\s*>",
]
_INSTRUCTION_RE = re.compile("|".join(f"(?:{p})" for p in _INSTRUCTION_PATTERNS), re.IGNORECASE)


def neutralize_instructions(text: str) -> Tuple[str, List[Tuple[int, int]]]:
    """Returns (text with instruction-like lines blanked, list of blanked (start, end) spans)."""
    out: List[str] = []
    spans: List[Tuple[int, int]] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if body.strip() and _INSTRUCTION_RE.search(body):
            spans.append((pos, pos + len(body)))
            out.append(" " * len(body) + line[len(body):])
        else:
            out.append(line)
        pos += len(line)
    return "".join(out), spans
