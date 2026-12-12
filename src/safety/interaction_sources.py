"""
Drug-drug interaction sources behind one adapter interface (B3).

- DDInterSource      : DDInter store, matched on RxNorm ingredient RXCUIs (CC BY-NC-SA 4.0).
- CuratedRuleSource  : label-cited rules in data/safety_rules/ddi_rules.json, matched on
                       normalized ingredient names. Kept as an overlay because the DDInter
                       download has no 'contraindicated' level and lacks some well-known
                       pairs (e.g. sildenafil + nitroglycerin, sertraline + tramadol).
- CompositeSource    : merges findings per medication pair; severity is the MAXIMUM across
                       sources (an overlay can raise, never lower, a severity) and every
                       source reference is kept.
All lookups are deterministic; no LLM is involved (rule 5).
"""

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Tuple

from src.schemas.canonical import AlertSeverity, NormalizedMedication
from src.nlp.text_utils import drug_matches

SEVERITY_RANK = {AlertSeverity.INFO: 0, AlertSeverity.MINOR: 1, AlertSeverity.MODERATE: 2, AlertSeverity.MAJOR: 3,
                 AlertSeverity.CONTRAINDICATED: 4}
# DDInter "Unknown" = listed without a severity: informational (fixes-6, user decision 2026-12-11; was moderate
# with action required, Phase B). INFO ranks lowest, so any graded finding for the same pair wins.
DDINTER_LEVEL = {"Major": AlertSeverity.MAJOR, "Moderate": AlertSeverity.MODERATE,
                 "Minor": AlertSeverity.MINOR, "Unknown": AlertSeverity.INFO}
NOT_GRADED_LABEL = "Interaction listed, severity not graded"


@dataclass
class InteractionFinding:
    med_a: NormalizedMedication
    med_b: NormalizedMedication
    severity: AlertSeverity
    title: str
    message: str
    clinical_rationale: str
    source_reference: str
    source_name: str
    source_version: str
    action_required: bool = True
    notes: List[str] = field(default_factory=list)
    rule_id: str = ""                    # the source rule (curated id, DDInter pair ids, reviewed rule id)


class InteractionSource(Protocol):
    name: str
    version: str

    def find(self, medications: List[NormalizedMedication]) -> List[InteractionFinding]: ...


class CuratedRuleSource:
    name = "curated_overlay"

    def __init__(self, rules_path: Path):
        self.rules = json.loads(rules_path.read_text(encoding="utf-8")) if rules_path.exists() else []
        self.version = ",".join(sorted({r.get("version", "unversioned") for r in self.rules})) or "none"

    def find(self, medications):
        out = []
        for rule in self.rules:
            for a, b in combinations(medications, 2):
                for x, y in ((a, b), (b, a)):
                    if drug_matches(x.generic_name, rule["drug_a"]) and drug_matches(y.generic_name, rule["drug_b"]):
                        out.append(InteractionFinding(
                            x, y, AlertSeverity(rule["severity"]), rule["title"], rule["message"],
                            rule["clinical_rationale"], rule["source_reference"], self.name,
                            rule.get("version", "unversioned"), rule.get("action_required", True),
                            rule_id=rule.get("id", "")))
                        break
        return out


class DDInterSource:
    name = "DDInter"

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._local = threading.local()
        meta = {k: json.loads(v) for k, v in self._conn().execute("SELECT key, value FROM meta")}
        self.meta = meta
        self.version = meta.get("release") or "unknown"
        self.license = meta.get("license")

    def _conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
            c.row_factory = sqlite3.Row
            self._local.conn = c
        return c

    @staticmethod
    def _route_ok(qualifier: Optional[str], med: NormalizedMedication) -> bool:
        # A route-qualified rule ("doxepin (topical)") applies only to that route. Unknown
        # route -> apply (conservative).
        return not qualifier or med.route is None or med.route == qualifier

    def find(self, medications):
        out = []
        for a, b in combinations(medications, 2):
            ia, ib = a.ingredient_rxcuis or ([a.rxnorm_cui] if a.rxnorm_cui else []), \
                     b.ingredient_rxcuis or ([b.rxnorm_cui] if b.rxnorm_cui else [])
            for x in ia:
                for y in ib:
                    if x == y:
                        continue
                    lo, hi = sorted((x, y))
                    for r in self._conn().execute(
                            "SELECT * FROM interactions WHERE rxcui_a = ? AND rxcui_b = ?", (lo, hi)):
                        med_lo, med_hi = (a, b) if x == lo else (b, a)
                        if not (self._route_ok(r["qualifier_a"], med_lo) and self._route_ok(r["qualifier_b"], med_hi)):
                            continue
                        level = r["level"]
                        graded = level != "Unknown"
                        notes = [] if graded else ["severity not graded by DDInter (level 'Unknown')"]
                        out.append(InteractionFinding(
                            a, b, DDINTER_LEVEL[level],
                            f"{level} interaction (DDInter)" if graded else f"{NOT_GRADED_LABEL} (DDInter)",
                            (f"DDInter lists a {level.lower()} interaction between {r['name_a']} and {r['name_b']}. "
                             if graded else
                             f"DDInter lists an interaction between {r['name_a']} and {r['name_b']} without a "
                             "severity (informational; no action required by this listing alone). ")
                            + ("The DDInter download files contain no mechanism or management text; consult a full "
                               "drug-interaction monograph before acting."),
                            "Interaction listed in DDInter (deterministic database lookup).",
                            (f"{self.version} ({r['ddinter_id_a']} / {r['ddinter_id_b']}), "
                             f"ddinter.scbdd.com, licence {self.license}"),
                            self.name, self.version, level == "Major", notes,
                            rule_id=f"ddinter:{r['ddinter_id_a']}/{r['ddinter_id_b']}"))
        return out


class ReviewedSource:
    """Phase I: pharmacist-approved interaction rules (src/knowledge), matched on ingredient RXCUIs."""
    name = "pharmacist_reviewed"
    version = "approved rules"

    def find(self, medications):
        from src.knowledge import runtime
        snap = runtime.current()
        out = []
        for a, b in combinations(medications, 2):
            ia = a.ingredient_rxcuis or ([a.rxnorm_cui] if a.rxnorm_cui else [])
            ib = b.ingredient_rxcuis or ([b.rxnorm_cui] if b.rxnorm_cui else [])
            seen = set()
            for x in ia:
                for y in ib:
                    r = snap.ddi(x, y) if x != y else None
                    if r is None or r["id"] in seen:
                        continue
                    seen.add(r["id"])
                    f = r["final"]
                    out.append(InteractionFinding(
                        a, b, AlertSeverity(f["severity"]), "pharmacist-reviewed interaction", f["message"],
                        "Approved interaction rule (deterministic lookup).", runtime.citation(r), self.name,
                        self.version, f["severity"] in ("contraindicated", "major"), rule_id=f"reviewed:{r['id']}"))
        return out


class CompositeSource:
    def __init__(self, sources: List[InteractionSource]):
        self.sources = sources

    @property
    def versions(self) -> Dict[str, str]:
        return {s.name: s.version for s in self.sources}

    def find(self, medications) -> List[List[InteractionFinding]]:
        """Findings grouped per unordered medication pair."""
        grouped: Dict[Tuple[str, str], List[InteractionFinding]] = {}
        for s in self.sources:
            for f in s.find(medications):
                key = tuple(sorted((f.med_a.id, f.med_b.id)))
                grouped.setdefault(key, []).append(f)
        return list(grouped.values())
