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

# Triggers that follow the entity within its clause.
_POST_TRIGGERS: List[Tuple[AssertionType, re.Pattern]] = [
    (AssertionType.POSSIBLE, re.compile(
        r"(?:\b(?:cannot\s+be\s+(?:ruled\s+out|excluded)|not\s+(?:ruled\s+out|excluded)|"
        r"(?:is|was)?\s*(?:suspected|possible|probable|likely|query|questionable))\b|\?)",
        re.IGNORECASE)),
    (AssertionType.ABSENT, re.compile(
        r"\b((?:was|is|has\s+been|been)?\s*ruled\s+out|excluded|not\s+present|unlikely|"
        r"absent|negative)\b", re.IGNORECASE)),
    (AssertionType.HISTORICAL, re.compile(
        r"\b(in\s+the\s+past|(?:years?|months?)\s+ago|resolved|in\s+remission)\b", re.IGNORECASE)),
]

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
