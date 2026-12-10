"""
Allergy statement extractor (A3, BR-024).

- Detects allergy statements anywhere in the document ("allergic to", "allergy to",
  "hypersensitive to", "intolerant of", "reaction to", an "Allergies:" header), not only
  under an Allergies header.
- Splits multiple allergens on and / , / ; / "/" / & (top level only, so
  "penicillin (rash, hives)" stays one entry) and captures reaction and severity.
- Distinguishes explicit none (NKDA) from not documented. Not documented is never
  treated as "no allergies": the result carries status "not_documented" so the
  pipeline flags it for review.
"""

import re
from typing import Callable, List, Optional, Tuple

from src.schemas.canonical import AllergyRecord, EvidenceSpan
from src.nlp.text_utils import strip_list_marker

ALLERGY_STATUS_DOCUMENTED = "documented"
ALLERGY_STATUS_NONE = "nkda"
ALLERGY_STATUS_NOT_DOCUMENTED = "not_documented"

_NONE_PAT = re.compile(
    r"(?<![A-Za-z])(nkda|nka|nkfa|no\s+known\s+(?:drug\s+|medication\s+)?allerg(?:y|ies)|"
    r"nil\s+known(?:\s+(?:drug\s+)?allerg(?:y|ies))?|denies\s+(?:any\s+)?(?:drug\s+)?allerg(?:y|ies)|"
    r"no\s+(?:drug\s+)?allerg(?:y|ies)(?!\s+to))(?![A-Za-z])",
    re.IGNORECASE,
)
# "Allergies: none" / "Allergy: nil" / "Allergies - no"
_HEADER_NONE = re.compile(r"^\s*(?:known\s+)?allerg(?:y|ies)\s*[:\-]\s*(?:none|nil|no|nkda|nka|n/a)\s*\.?\s*$",
                          re.IGNORECASE)
_HEADER = re.compile(r"^\s*(?:known\s+|drug\s+)?allerg(?:y|ies)\s*[:\-]\s*(?P<body>.*)$", re.IGNORECASE)
# "Allergies Penicillin" / "Allergy penicillin, sulfa": no colon. Read only when every item is an
# allergen (is_allergen), so "Allergies reviewed" or "Allergy clinic next month" are not allergies (RB-8).
_HEADER_NO_COLON = re.compile(r"^\s*(?:known\s+|drug\s+)?allerg(?:y|ies)\s+(?!(?:to|of|status)\b)(?P<body>[A-Za-z].*)$",
                              re.IGNORECASE)
_STATEMENT = re.compile(
    r"(?<![A-Za-z])(?:allergic\s+to|allerg(?:y|ies)\s+to|hypersensitiv(?:e|ity)\s+to|"
    r"intoleran(?:t|ce)\s+(?:of|to)|(?:adverse\s+)?reactions?\s+to)\s*:?\s*(?P<body>[^.\n]+)",
    re.IGNORECASE,
)
# Negated statement immediately before the trigger: "not allergic to", "no allergy to".
_NEGATED_BEFORE = re.compile(r"(?:\bnot|\bno|\bdenies|\bnever)\s*$", re.IGNORECASE)

_REACTION_SPLIT = re.compile(r"\s+(?:-|–|->|→|causing|causes|caused|with|leading\s+to|resulting\s+in)\s+",
                             re.IGNORECASE)
_ITEM_SEP = re.compile(r"\s*(?:,|;|/|&|\+|\band\b)\s*", re.IGNORECASE)
_SEVERITY = re.compile(r"\b(mild|moderate|severe|life[\s-]*threatening|anaphyla\w*)\b", re.IGNORECASE)
_TRAILING_NOISE = re.compile(r"\b(?:drugs?|class|group|allerg(?:y|ies)|antibiotics?)\b\s*$", re.IGNORECASE)


def _split_top_level(body: str) -> List[Tuple[str, int]]:
    """Split on separators outside parentheses; returns (item, offset)."""
    items, depth, start = [], 0, 0
    i = 0
    while i < len(body):
        ch = body[i]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif depth == 0:
            m = _ITEM_SEP.match(body, i)
            if m and m.end() > i and (m.group(0).strip() or body[i] in ",;/&+"):
                # Only treat 'and' as separator when surrounded by whitespace (regex \b ensures word)
                items.append((body[start:i], start))
                start = m.end()
                i = m.end()
                continue
        i += 1
    items.append((body[start:], start))
    return [(t, o) for t, o in items if t.strip()]


def _parse_item(item: str) -> Tuple[str, Optional[str], Optional[str]]:
    reaction = None
    paren = re.search(r"\(([^)]*)\)", item)
    if paren:
        reaction = paren.group(1).strip() or None
        item = (item[:paren.start()] + item[paren.end():]).strip()
    parts = _REACTION_SPLIT.split(item, maxsplit=1)
    if len(parts) == 2:
        item, rx = parts[0], parts[1].strip()
        reaction = f"{reaction}; {rx}" if reaction else rx
    substance = _TRAILING_NOISE.sub("", item.strip(" :-.\t")).strip(" :-.\t")
    severity = None
    sev = _SEVERITY.search(reaction or "")
    if sev:
        word = sev.group(1).lower()
        severity = "severe" if (word.startswith("anaphyla") or "threat" in word) else word
    return substance, reaction, severity


def is_status_line(line: str) -> bool:
    """An explicit "no allergies" statement (NKDA, "Allergies: none")."""
    return bool(_HEADER_NONE.match(line) or _NONE_PAT.search(line))


class AllergyExtractor:
    def __init__(self, is_allergen: Optional[Callable[[str], bool]] = None):
        """is_allergen(substance) -> True for a drug / drug class / known allergen. With it, lines under
        an empty "Allergies:" heading are taken only while they are allergens (an empty heading must
        not swallow the diagnoses and prescriptions that follow, RB-7), and "Allergies X" without a
        colon is read when X is an allergen (RB-8)."""
        self.is_allergen = is_allergen

    def _all_allergens(self, body: str) -> bool:
        items = [_parse_item(i)[0] for i, _ in _split_top_level(body)]
        return bool(items) and all(len(x) >= 3 and self.is_allergen(x) for x in items)

    def extract(self, text: str) -> Tuple[str, List[AllergyRecord], List[str]]:
        """Returns (status, records, flags)."""
        records: List[AllergyRecord] = []
        seen = set()
        none_stated = False
        flags: List[str] = []

        lines = text.splitlines(keepends=True)
        offset = 0
        in_header_block = False
        for raw in lines:
            line_start = offset
            offset += len(raw)
            line = raw.rstrip("\r\n")
            if not line.strip():
                in_header_block = False
                continue

            if _HEADER_NONE.match(line) or _NONE_PAT.search(line):
                none_stated = True
                in_header_block = False
                continue

            bodies: List[Tuple[str, int]] = []
            header = _HEADER.match(line)
            if header:
                body = header.group("body")
                if body.strip():
                    bodies.append((body, line_start + header.start("body")))
                    in_header_block = False
                else:
                    in_header_block = True  # list follows on next lines
                    continue
            elif in_header_block:
                stripped = strip_list_marker(line)
                if ":" in stripped or not stripped or                         (self.is_allergen is not None and not self._all_allergens(stripped)):
                    in_header_block = False      # the allergy list ended; this line belongs to the note
                else:
                    bodies.append((stripped, line_start + line.find(stripped)))
            elif self.is_allergen is not None:
                nc = _HEADER_NO_COLON.match(line)
                if nc and self._all_allergens(nc.group("body")):
                    header = nc
                    bodies.append((nc.group("body"), line_start + nc.start("body")))
            if not header:
                for m in _STATEMENT.finditer(line):
                    if _NEGATED_BEFORE.search(line[:m.start()]):
                        continue
                    bodies.append((m.group("body"), line_start + m.start("body")))

            for body, body_start in bodies:
                for item, item_off in _split_top_level(body):
                    substance, reaction, severity = _parse_item(item)
                    if len(substance) < 3:
                        continue
                    key = substance.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    s = body_start + item_off + (len(item) - len(item.lstrip()))
                    records.append(AllergyRecord(
                        substance=substance,
                        reaction=reaction,
                        severity=severity,
                        evidence=EvidenceSpan(page=1, start=s, end=s + len(item.strip()), text=item.strip()),
                    ))

        if records:
            if none_stated:
                flags.append("allergy_status_conflicting")
            return ALLERGY_STATUS_DOCUMENTED, records, flags
        if none_stated:
            return ALLERGY_STATUS_NONE, records, flags
        flags.append("allergy_status_not_documented")
        return ALLERGY_STATUS_NOT_DOCUMENTED, records, flags
