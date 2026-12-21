"""
Clinical Assertion and Negation Detector
Complies with FSD §3.4 (Module M4) and BRD §8.1 (BR-006, BRU-2).

NegEx/ConText-style assertion logic:
- Triggers are detected both before the entity (within the same clause) and at the
  start of the entity phrase itself ("No pneumonia", "h/o diabetes", "Rule out TB").
- Scope terminates at sentence/clause boundaries (. ; newline) and at termination
  words (but, however, although, except, aside from, apart from).
- Pseudo-triggers ("no change", "not only", "gram negative") are neutralised first.
- "cannot be ruled out" / "not ruled out" are uncertainty, not negation.
"""

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple
from src.schemas.canonical import AssertionType

# Pseudo-triggers: contain a trigger word but do not change assertion.
PSEUDO_TRIGGERS = re.compile(
    r"\b(no\s+(?:change|increase|decrease|further|significant\s+change|new)|not\s+only|"
    r"gram[\s-]+negative|not\s+necessarily|no\s+longer\s+on)\b",
    re.IGNORECASE,
)

# Ordered by priority. Uncertainty phrases containing negation words come first.
_PRE_TRIGGERS: List[Tuple[AssertionType, re.Pattern]] = [
    (AssertionType.POSSIBLE, re.compile(
        r"\b(cannot\s+be\s+(?:ruled\s+out|excluded)|can\s*not\s+rule\s+out|not\s+(?:ruled\s+out|excluded))\b",
        re.IGNORECASE)),
    (AssertionType.ABSENT, re.compile(
        r"(?<![A-Za-z])(no|not|denies|denied|denying|without|negative\s+for|ruled\s+out|"
        r"free\s+of|absence\s+of|never\s+had|nil|resolved\s+(?:and\s+)?no)(?![A-Za-z])",
        re.IGNORECASE)),
    (AssertionType.FAMILY, re.compile(
        r"(?<![A-Za-z])(family\s+history\s+of|family\s+h/o|f/h/o|fhx|fh\s*:|fh\s+of|"
        r"(?:mother|father|brother|sister|sibling|parent|grandmother|grandfather|aunt|uncle)\s+"
        r"(?:had|has|with|diagnosed\s+with)|maternal|paternal)(?![A-Za-z])",
        re.IGNORECASE)),
    (AssertionType.HISTORICAL, re.compile(
        r"(?<![A-Za-z])(history\s+of|h/o|hx\s+of|past\s+medical\s+history(?:\s+of)?|past\s+history(?:\s+of)?|"
        r"pmh|pmhx|status\s+post|s/p|previous(?:ly)?|resolved|"
        # RB-14. "prior to admission" is the current illness; "past week" is a time span; "old" after
        # an age ("65 year old", "45-year-old") is not a cue, and ICD-10-CM indexes "old myocardial
        # infarction" (I25.2) as its own active concept.
        r"prior(?!\s+to\b)|"
        r"past(?!\s+(?:\d+|few|several|couple|week|month|day|year|night|hour|weekend|fortnight)s?\b)|"
        r"(?<!-)(?<!year\s)(?<!years\s)(?<!yr\s)(?<!yrs\s)(?<!month\s)(?<!months\s)(?<!week\s)(?<!weeks\s)"
        r"(?<!day\s)(?<!days\s)old(?!\s+(?:myocardial\s+infarction|mi|age)\b))(?![A-Za-z])",
        re.IGNORECASE)),
    # fixes-6: a condition named only as something to watch for or act on IF it happens is not documented.
    (AssertionType.HYPOTHETICAL, re.compile(
        r"(?<![A-Za-z])(in\s+case\s+of|watch(?:\s+out)?\s+for|monitor(?:ing)?\s+for|warned\s+(?:about|of)|"
        r"if)(?![A-Za-z])",
        re.IGNORECASE)),
    (AssertionType.POSSIBLE, re.compile(
        r"(?:(?<![A-Za-z])(rule\s+out|r/o|possible|possibly|probable|probably|suspected|suspect|"
        r"suspicion\s+of|questionable|query|likely|evaluation\s+for|evaluate\s+for|eval\s+for|"
        r"evaluating\s+for|differential(?:\s+diagnosis)?|ddx|presumed|impending)(?![A-Za-z])|\?)",
        re.IGNORECASE)),
]

# Context-window only (fixes-6): "risk of coma" in a sentence does not document coma. Not a leading trigger of
# a diagnosis phrase: "At risk for falls" documents a risk status the FY2027 index codes itself
# (At risk, for, falling -> Z91.81), so the phrase stays present.
_WINDOW_ONLY_TRIGGERS: List[Tuple[AssertionType, re.Pattern]] = [
    (AssertionType.HYPOTHETICAL, re.compile(r"(?<![A-Za-z])(?:at\s+)?risks?\s+(?:of|for)(?![A-Za-z])", re.IGNORECASE)),
]

# A past-life-stage cue (RB-48): "in childhood", "during childhood", "as a child". Not "since childhood" (ongoing)
# and not "childhood X" / "X of childhood" (named conditions).
_LIFE_STAGE = r"(?:in|during)\s+(?:early\s+)?childhood|as\s+an?\s+(?:child|infant|baby|toddler|teenager|adolescent)"

# Triggers that follow the entity within its clause.
_POST_TRIGGERS: List[Tuple[AssertionType, re.Pattern]] = [
    (AssertionType.POSSIBLE, re.compile(
        r"(?:\b(?:cannot\s+be\s+(?:ruled\s+out|excluded)|not\s+(?:yet\s+)?(?:ruled\s+out|excluded)|"
        # RB-49: "to be excluded" is a rule-out still pending, not an exclusion
        r"(?:needs?\s+)?to\s+be\s+(?:excluded|ruled\s+out)|"
        r"(?:is|was)?\s*(?:suspected|possible|probable|likely|query|questionable))\b|\?)",
        re.IGNORECASE)),
    (AssertionType.ABSENT, re.compile(
        r"\b((?:was|is|has\s+been|been)?\s*ruled\s+out|excluded|not\s+present|unlikely|"
        r"absent|negative)\b", re.IGNORECASE)),
    (AssertionType.HISTORICAL, re.compile(
        rf"\b(in\s+the\s+past|(?:years?|months?)\s+ago|resolved|in\s+remission|{_LIFE_STAGE})\b", re.IGNORECASE)),
]

# RB-48 / RB-49: post-posed cues that state the status of the diagnosis itself, at the END of a list fragment. A
# fragment that is only such a cue ("resolved", "to be excluded") or a modifier with one ("typical to be excluded")
# is not a diagnosis: it belongs to the part before it. Test / finding cues ("negative", "absent", "not present",
# "unlikely") are not status cues: they usually have their own subject ("troponin negative", "breath sounds
# absent"), so they never pull a fragment into the diagnosis before it; they still cover coordinated items.
_END = r"\s*[.,;:]*\s*$"
_STATUS_CUES: List[Tuple[AssertionType, re.Pattern]] = [
    (AssertionType.POSSIBLE, re.compile(
        r"\b(?:(?:cannot|can\s*not|could\s+not)\s+be\s+(?:excluded|ruled\s+out)|not\s+(?:yet\s+)?(?:excluded|ruled\s+out)|"
        r"(?:needs?\s+)?to\s+be\s+(?:excluded|ruled\s+out))" + _END, re.IGNORECASE)),
    (AssertionType.ABSENT, re.compile(
        r"\b(?:(?:has\s+been|have\s+been|was|were|is|been)\s+)?(?:excluded|ruled\s+out)" + _END, re.IGNORECASE)),
    (AssertionType.HISTORICAL, re.compile(
        r"\b(?:(?:now|since|has|have|had|fully|completely)\s+)?(?:resolved|in\s+(?:full\s+|partial\s+)?remission|"
        + _LIFE_STAGE + r")" + _END, re.IGNORECASE)),
]
_FINDING_CUES = re.compile(r"\b(?:not\s+present|unlikely|absent|negative)" + _END, re.IGNORECASE)


def trailing_cue(phrase: str, status_only: bool = True) -> Optional[Tuple[AssertionType, str]]:
    """(assertion, head) when the phrase ENDS with a post-posed not-present cue; head is the text before the cue.
    status_only: only the diagnosis-status cues (_STATUS_CUES); otherwise test / finding cues count too."""
    cleaned = _neutralise_pseudo(phrase)
    for assertion, pat in _STATUS_CUES:
        m = pat.search(cleaned)
        if m:
            return assertion, phrase[:m.start()].strip(" ,;:-\t")
    if not status_only:
        m = _FINDING_CUES.search(cleaned)
        if m:
            return AssertionType.ABSENT, phrase[:m.start()].strip(" ,;:-\t")
    return None

# Clause boundaries that end a trigger's scope (ConText termination).
_SCOPE_BOUNDARY = re.compile(
    r"[.;\n]|\b(?:but|however|although|though|except|aside\s+from|apart\s+from|which|who)\b",
    re.IGNORECASE,
)

# Leading-trigger detection for an entity phrase: the trigger must sit at the very
# start of the phrase (optionally after other triggers / filler like "of", "for").
_LEADING_FILLER = re.compile(r"^[\s:,\-]*(?:of|for|to|any|signs\s+of|evidence\s+of|h/o)?[\s:,\-]*",
                             re.IGNORECASE)


# Subject prefix allowed before a leading trigger: "Patient denies fever", "Pt has no rash".
_SUBJECT_PREFIX = re.compile(
    r"^(?:(?:the\s+)?(?:patient|pt|he|she|they)\s+)(?:(?:has|had|have|reports?|is|was|with)\s+)?",
    re.IGNORECASE)


@dataclass
class PhraseAssertion:
    assertion: AssertionType
    trigger: Optional[str]      # the trigger text that set the assertion (None = default present)
    core_text: str              # phrase with the leading trigger removed (concept text)


def _neutralise_pseudo(text: str) -> str:
    return PSEUDO_TRIGGERS.sub(lambda m: " " * len(m.group(0)), text)


def _last_clause(text: str) -> str:
    parts = _SCOPE_BOUNDARY.split(text)
    return parts[-1] if parts else text


def _first_clause(text: str) -> str:
    parts = _SCOPE_BOUNDARY.split(text)
    return parts[0] if parts else text


class AssertionDetector:
    def __init__(self, window_size_words: int = 6):
        self.window_size = window_size_words

    # ------------------------------------------------------------------ phrase level
    def analyze_phrase(self, phrase: str) -> PhraseAssertion:
        """
        Assertion for a single entity phrase (one part of a split diagnosis line).
        Looks for a trigger at the start of the phrase and for post-triggers after it.
        """
        cleaned = _neutralise_pseudo(phrase)
        lead = cleaned.lstrip()
        subj = _SUBJECT_PREFIX.match(lead)
        if subj and subj.end() < len(lead):
            lead = lead[subj.end():]
        offset = len(cleaned) - len(lead)

        for assertion, pat in _PRE_TRIGGERS:
            m = pat.match(lead)
            if m:
                rest = lead[m.end():]
                # Allow chained triggers ("no h/o", "family history of possible"): keep the
                # highest-priority one (this one) and strip any further leading triggers.
                rest = self._strip_leading_triggers(rest)
                core = rest.strip(" :,-\t") or phrase.strip()
                return PhraseAssertion(assertion, phrase[offset + m.start(): offset + m.end()], core)

        for assertion, pat in _POST_TRIGGERS:
            m = pat.search(_first_clause(cleaned))
            if m and m.start() > 0:
                core = phrase[: m.start()].strip(" :,-\t") or phrase.strip()
                return PhraseAssertion(assertion, m.group(0).strip(), core)

        return PhraseAssertion(AssertionType.PRESENT, None, phrase.strip())

    def _strip_leading_triggers(self, text: str) -> str:
        changed = True
        while changed:
            changed = False
            text = _LEADING_FILLER.sub("", text, count=1)
            for _, pat in _PRE_TRIGGERS:
                m = pat.match(text)
                if m:
                    text = text[m.end():]
                    changed = True
                    break
        return text

    # ------------------------------------------------------------------ span level
    def detect_assertion(self, full_text: str, span_start: int, span_end: int) -> AssertionType:
        """
        Assertion status of full_text[span_start:span_end].
        Checks (1) triggers before the span within the same clause, limited to the
        window; (2) a leading trigger inside the span; (3) post-triggers after the span
        within the same clause.
        """
        pre_clause = _neutralise_pseudo(_last_clause(full_text[:span_start]))
        words_pre = pre_clause.split()
        scoped_pre = " ".join(words_pre[-self.window_size:])

        for assertion, pat in _PRE_TRIGGERS + _WINDOW_ONLY_TRIGGERS:
            if pat.search(scoped_pre):
                return assertion

        inner = self.analyze_phrase(full_text[span_start:span_end])
        if inner.trigger is not None:
            return inner.assertion

        post_clause = _neutralise_pseudo(_first_clause(full_text[span_end:]))
        scoped_post = " ".join(post_clause.split()[: self.window_size])
        for assertion, pat in _POST_TRIGGERS:
            if pat.search(scoped_post):
                return assertion

        return AssertionType.PRESENT
