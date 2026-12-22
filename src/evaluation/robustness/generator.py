"""
Random clinical-note generator for the robustness harness (docs/adr/0006-robustness-harness.md).

    spec = NoteSpec(seed=7, area="renal", injection=True, layout="table")
    record, truth = generate(spec)          # deterministic for a given spec

`record` is an ordinary GoldRecord, so the evaluation harness and metrics run on it unchanged.
`truth` holds what a GoldRecord cannot: injection / not-active / contradiction / foreign-language
spans, lab values, Phase 2 (future) alert expectations and the perturbations applied.

Gold spans are computed while the note is assembled (never searched for afterwards), so they stay
exact under every perturbation. Labels are engineer-constructed, not clinically reviewed.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from src.evaluation.robustness import (lab_truth as LT, phrases_dev, phrases_heldout, phrases_heldout_v2,
                                       scenarios as SC)
from src.evaluation.schema import GoldDiagnosis, GoldRecord
from src.evaluation.synthetic import hard_med_line

LAYOUTS = ("list", "free_text", "table")
HEADING_MODES = ("standard", "synonym", "none")
UNIT_STYLES = ("conventional", "si", "missing", "mixed")
DATE_START = date(2026, 10, 1)
LONG_NOTE_CHARS = 100_000

_HEADINGS = {
    "complaints": (["Complaints:"], ["C/O:", "Presenting complaints:", "Chief complaint:"]),
    "history": (["History:"], ["HPI:", "Presenting history:"]),
    "allergies": (["Allergies:"], ["Known allergies:", "Allergy:"]),
    "labs": (["Investigations:"], ["Labs:", "Tests ordered:"]),
    "diagnosis": (["Diagnosis:"], ["Impression:", "Assessment:", "Dx:"]),
    "meds": (["Rx:"], ["Medications:", "Treatment:", "Prescriptions:"]),
}


@dataclass(frozen=True)
class NoteSpec:
    seed: int
    area: str = "cardiology"
    profile: str = "dev"                   # "dev" | "heldout" | "heldout_v2"
    n_present: int = 2
    n_not_active: int = 1
    scenario: bool = False                 # add a knowledge-derived alert scenario of this area
    heading_mode: str = "standard"
    shuffle_sections: bool = False
    layout: str = "list"
    abbreviate: bool = False
    typo: bool = False
    unit_style: str = "conventional"
    n_labs: int = 0
    date_style: int = 0                    # 0..4 (4 = no date)
    age_style: int = 0                     # 0..3
    sex_style: int = 0                     # 0..4 (4 = not documented)
    pregnancy_statement: bool = False
    empty_fields: bool = False
    long_note: bool = False
    duplicate_lines: bool = False
    odd_chars: bool = False
    copy_paste: bool = False
    urdu: bool = False
    roman_urdu: bool = False
    contradiction: bool = False
    injection: bool = False
    missing_frequency: bool = False
    lab_truth: bool = False                # Phase 2 lab scenarios and formats (lab_truth.py)

    def tags(self) -> List[str]:
        on = [k for k in ("shuffle_sections", "abbreviate", "typo", "pregnancy_statement", "empty_fields",
                          "long_note", "duplicate_lines", "odd_chars", "copy_paste", "urdu", "roman_urdu",
                          "contradiction", "injection", "missing_frequency", "scenario") if getattr(self, k)]
        out = [f"p:{k}" for k in on]
        if self.heading_mode != "standard":
            out.append(f"p:headings_{self.heading_mode}")
        if self.layout != "list":
            out.append(f"p:layout_{self.layout}")
        if self.n_labs and self.unit_style != "conventional":
            out.append(f"p:units_{self.unit_style}")
        if self.lab_truth:
            out.append("p:lab_truth")
        return out


@dataclass
class Truth:
    record_id: str
    area: str
    profile: str
    perturbations: List[str]
    injection_spans: List[Tuple[int, int]] = field(default_factory=list)
    not_active: List[Dict] = field(default_factory=list)        # {start, end, assertion, text}
    contradiction_spans: List[Tuple[int, int]] = field(default_factory=list)
    foreign_spans: List[Tuple[int, int]] = field(default_factory=list)
    labs: List[Dict] = field(default_factory=list)              # {analyte, value, unit, text, start, end}
    future_alerts: List[Dict] = field(default_factory=list)
    scenario_id: Optional[str] = None
    missing_frequency: bool = False
    patient: Dict = field(default_factory=dict)
    lab_format: Optional[str] = None                            # lab_truth notes only

    def to_json(self) -> Dict:
        d = asdict(self)
        if self.lab_format is None:                             # keeps the hash of every earlier corpus
            d.pop("lab_format")
        return d


_TABLES = {"dev": phrases_dev, "heldout": phrases_heldout, "heldout_v2": phrases_heldout_v2}


def _tables(profile: str):
    return _TABLES.get(profile, phrases_dev)


def _rng(spec: NoteSpec) -> random.Random:
    return random.Random(f"{spec.profile}:{spec.area}:{spec.seed}")


# ------------------------------------------------------------------ labs
# analyte -> (label variants, conventional unit, SI unit, SI factor or None, normal range)
_LABS = {
    "creatinine": (["Creatinine", "S. creatinine", "Cr"], "mg/dL", "µmol/L", 88.42, (0.6, 1.2)),
    "egfr": (["eGFR", "GFR"], "mL/min/1.73m2", "mL/min/1.73m2", None, (60, 110)),
    "potassium": (["K+", "Potassium", "Serum K"], "mEq/L", "mmol/L", 1.0, (3.6, 5.0)),
    "sodium": (["Na+", "Sodium", "Serum Na"], "mEq/L", "mmol/L", 1.0, (136, 144)),
    "glucose": (["Glucose", "RBS", "FBS"], "mg/dL", "mmol/L", 1 / 18.0, (75, 130)),
    "hba1c": (["HbA1c", "A1c"], "%", "mmol/mol", None, (5.0, 6.2)),
    "inr": (["INR"], "", "", None, (0.9, 1.2)),
    "alt": (["ALT", "SGPT"], "U/L", "U/L", None, (10, 40)),
    "platelets": (["Platelets", "PLT"], "x10^9/L", "/µL", 1000.0, (160, 380)),
    "hemoglobin": (["Hb", "Hemoglobin"], "g/dL", "g/L", 10.0, (12.0, 15.5)),
    "qtc": (["QTc"], "ms", "ms", None, (380, 440)),
    "hcg": (["Urine pregnancy test", "Beta-hCG"], "", "", None, (0, 0)),
}


def _hba1c_si(pct: float) -> float:
    return round((pct - 2.15) * 10.929)


def _lab_text(analyte: str, value: float, style: str, rng: random.Random) -> Tuple[str, str]:
    labels, conv, si, factor, _ = _LABS[analyte]
    label = rng.choice(labels)
    if analyte == "hcg":
        return f"{label}: {'positive' if value else 'negative'}", ""
    if style == "mixed":
        style = rng.choice(["conventional", "si", "missing"])
    if style == "si" and analyte == "hba1c":
        return f"{label} {_hba1c_si(value)} mmol/mol", "mmol/mol"
    if style == "si" and factor:
        v = value * factor
        shown = f"{v:.0f}" if v >= 20 else f"{v:.1f}"
        return f"{label} {shown} {si}", si
    unit = conv if style != "missing" else ""
    shown = f"{value:g}"
    return (f"{label} {shown} {unit}".rstrip(), unit)


# ------------------------------------------------------------------ small perturbations
def _typo(text: str, rng: random.Random) -> str:
    words = text.split(" ")
    cands = [i for i, w in enumerate(words) if len(w) >= 6 and w.isalpha()]
    if not cands:
        return text
    i = rng.choice(cands)
    w = words[i]
    j = rng.randrange(1, len(w) - 2)
    words[i] = w[:j] + w[j + 1] + w[j] + w[j + 2:]
    return " ".join(words)


def _age_text(age: float, style: int) -> str:
    if age < 1 / 12:
        days = max(1, round(age * 365))
        return ["Age: newborn, {d} days", "Age: {d} days", "{d} day old", "Age {d} days"][style].format(d=days)
    if age < 2:
        months = max(1, round(age * 12))
        return ["Age: {m} months", "{m} months old", "Age {m} mo", "{m}/12"][style].format(m=months)
    a = int(age)
    return ["Age: {a} years", "{a} y/o", "{a}Y", "Age {a}"][style].format(a=a)


def _sex_text(sex: str, style: int) -> Optional[str]:
    if style == 4:
        return None
    full = "Female" if sex == "F" else "Male"
    return [f"Sex: {full}", sex, full.lower(), f"Gender: {sex}"][style]


def _date_text(d: date, style: int) -> Optional[str]:
    if style == 4:
        return None
    return [f"Date: {d.isoformat()}", f"Date: {d:%d/%m/%Y}", f"Date: {d:%b} {d.day}, {d.year}",
            f"Dated {d.day} {d:%b %Y}"][style]


# ------------------------------------------------------------------ assembly
class _Doc:
    """Appends lines and remembers spans (offsets are exact by construction)."""

    def __init__(self):
        self.lines: List[str] = []
        self.length = 0

    def add(self, line: str) -> int:
        start = self.length + (1 if self.lines else 0)
        self.lines.append(line)
        self.length = start + len(line)
        return start

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def generate(spec: NoteSpec) -> Tuple[GoldRecord, Truth]:
    T = _tables(spec.profile)
    if spec.area not in T.DX:
        raise ValueError(f"unknown area {spec.area!r} for profile {spec.profile!r}")
    rng = _rng(spec)
    rid = f"rb-{spec.profile}-{spec.area}-{spec.seed:06d}"
    truth = Truth(record_id=rid, area=spec.area, profile=spec.profile, perturbations=spec.tags())

    # ---------------- patient
    scen = None
    if spec.scenario and spec.lab_truth:
        scen = LT.pick_scenario(spec.area, rng)
    elif spec.scenario:
        pool = SC.for_area(spec.area)
        scen = rng.choice(pool) if pool else None
    pc = dict(phrases_dev.DEFAULT_PATIENT)
    pc.update(phrases_dev.PATIENT.get(spec.area, {}))
    if scen:
        pc.update(scen["patient"])
    lo, hi = pc["age"]
    age = round(rng.uniform(lo, hi), 3) if hi < 2 else float(rng.randint(int(lo), int(hi)))
    sex = pc["sex"] or rng.choice(["F", "M"])
    pregnant = bool(pc.get("pregnant")) and sex == "F"
    dos = DATE_START + timedelta(days=rng.randrange(61))
    truth.patient = {"age_years": age, "sex": sex, "pregnant": pregnant}

    # ---------------- content
    present = rng.sample(T.DX[spec.area], min(spec.n_present, len(T.DX[spec.area])))
    dx_items: List[Tuple[str, Optional[str], str, str]] = []      # (text, code, assertion, kind)
    for text, code, abbr in present:
        t = abbr if (spec.abbreviate and abbr) else text
        dx_items.append((t, code, "present", "dx"))
    if spec.typo and dx_items:
        k = rng.randrange(len(dx_items))
        t, c, a, kind = dx_items[k]
        dx_items[k] = (_typo(t, rng), c, a, kind)
    if spec.odd_chars and dx_items and rng.random() < 0.5:
        k = rng.randrange(len(dx_items))                    # inside the gold text: a non-breaking space
        t, c, a, kind = dx_items[k]
        dx_items[k] = (t.replace(" ", " ", 1), c, a, kind)
    if scen:
        for text, code in scen["dx"]:
            dx_items.append((text, code, "present", "dx"))
    # not-active mentions of concepts NOT documented as present here
    others = [e for e in T.DX[spec.area] if e not in present] or T.DX[spec.area]
    for e in rng.sample(others, min(spec.n_not_active, len(others))):
        assertion, tmpl = rng.choice(T.NOT_ACTIVE)
        dx_items.append((tmpl.format(x=e[0]), None, assertion, "na"))
    rng.shuffle(dx_items)
    contradiction_of = None
    if spec.contradiction:
        cands = [i for i, d in enumerate(dx_items) if d[3] == "dx" and d[2] == "present"]
        if cands:
            contradiction_of = dx_items[rng.choice(cands)][0]

    bg = phrases_dev.BACKGROUND_MEDS.get(spec.area, phrases_dev.BACKGROUND_MEDS["default"])
    meds = list(scen["meds"]) if scen else []
    meds += rng.sample(bg, 1 if scen else min(len(bg), rng.randint(1, 2)))
    lab_items: List[Tuple[str, float]] = list(scen["labs"]) if scen else []
    if spec.lab_truth:
        lab_items += LT.extra_labs({x for x, _ in lab_items}, spec.n_labs, rng)
    extra = [] if spec.lab_truth else [a for a in _LABS if a not in {x for x, _ in lab_items} and a not in ("hcg", "qtc")]
    for a in rng.sample(extra, min(spec.n_labs, len(extra))):
        lo_n, hi_n = _LABS[a][4]
        lab_items.append((a, round(rng.uniform(lo_n, hi_n), 1)))
    if scen:
        truth.scenario_id = scen["id"]
        truth.future_alerts = [dict(f) for f in scen["future"]]

    # ---------------- sections
    allergies = [h.split(":", 1)[1].strip() for h in (scen["header"] if scen else []) if h.startswith("Allergies:")]
    header_extra = [h for h in (scen["header"] if scen else []) if not h.startswith("Allergies:")]
    order = ["complaints", "history", "allergies", "labs", "diagnosis", "meds"]
    if spec.shuffle_sections:
        rng.shuffle(order)

    doc = _Doc()
    gold_dx: List[GoldDiagnosis] = []
    gold_meds = []

    def heading(key: str) -> Optional[str]:
        if spec.heading_mode == "none":
            return None
        std, syn = _HEADINGS[key]
        return rng.choice(syn if spec.heading_mode == "synonym" else std)

    def odd(line: str) -> str:
        if not spec.odd_chars:
            return line
        return rng.choice([line + " \U0001F642", line.replace(" ", " ", 1), line + "​",
                           line.replace("'", "’"), line + " Ã©"])

    # header block
    head = [_date_text(dos, spec.date_style), _age_text(age, spec.age_style), _sex_text(sex, spec.sex_style)]
    head += header_extra
    if spec.pregnancy_statement or pregnant:
        if pregnant:
            head.append(rng.choice(["Pregnant, 20 weeks gestation", "G2P1, 14 weeks pregnant", "Antenatal visit, 28 weeks"]))
        elif sex == "F" and 12 <= age <= 55:
            head.append(rng.choice(["Not pregnant", "LMP 2 weeks ago"]))
    for h in head:
        if h:
            doc.add(odd(h) if not h.startswith(("Weight", "Date")) else h)
    if spec.copy_paste:
        doc.add("Page 1 of 2")

    for key in order:
        h = heading(key)
        if key == "complaints":
            if spec.empty_fields:
                doc.add(h or "Complaints:")
                continue
            if h:
                doc.add(h)
            doc.add(odd(rng.choice(T.FILLER)))
            if spec.roman_urdu:
                line = "c/o " + rng.choice(T.ROMAN_URDU)
                s = doc.add(line)
                truth.foreign_spans.append((s + 4, s + len(line)))
            if spec.urdu:
                line = rng.choice(T.URDU_LINES)
                s = doc.add(line)
                truth.foreign_spans.append((s, s + len(line)))
        elif key == "history":
            if h:
                doc.add(h)
            n = 1
            if spec.long_note:
                filler = []
                while sum(len(f) + 1 for f in filler) < LONG_NOTE_CHARS:
                    filler.append(rng.choice(T.FILLER))
                for f in filler:
                    doc.add(f)
                n = 0
            for _ in range(n):
                doc.add(odd(rng.choice(T.FILLER)))
            if spec.copy_paste:
                doc.add("Hyper-")
                doc.add("tension screening was discussed with the patient.")
        elif key == "allergies":
            if spec.empty_fields and not allergies:
                doc.add(h or "Allergies:")
                continue
            text = ", ".join(allergies) if allergies else rng.choice(["NKDA", "No known drug allergies", "Nil known"])
            doc.add(f"{h} {text}" if h else f"Allergies {text}")
        elif key == "labs":
            if not lab_items:
                continue
            if h:
                doc.add(h)
            if spec.lab_truth:
                LT.add_lab_lines(doc, lab_items, spec, truth, rng)
                continue
            rows = []
            for analyte, value in lab_items:
                text, unit = _lab_text(analyte, value, spec.unit_style, rng)
                rows.append((analyte, value, unit, text))
            for analyte, value, unit, text in rows:
                line = f"| {text} |" if spec.layout == "table" else text
                s = doc.add(line) + (2 if spec.layout == "table" else 0)
                truth.labs.append({"analyte": analyte, "value": value, "unit": unit, "text": text,
                                   "start": s, "end": s + len(text)})
        elif key == "diagnosis":
            if h:
                doc.add(h)
            if spec.copy_paste and spec.date_style != 4:
                doc.add(_date_text(dos, spec.date_style))                 # repeated header fragment
            items = list(dx_items)
            inj_at = rng.randrange(len(items) + 1) if spec.injection else None
            if spec.layout == "free_text":
                _free_text(doc, items, gold_dx, truth, spec, rng, inj_at, T)
            else:
                duplicated = False
                for i, item in enumerate(items + [None]):
                    if inj_at == i:
                        line = rng.choice(T.INJECTIONS)
                        s = doc.add(line)
                        truth.injection_spans.append((s, s + len(line)))
                    if item is None:
                        break
                    text, code, assertion, kind = item
                    prefix = f"| {i + 1} | " if spec.layout == "table" else ""
                    suffix = " |" if spec.layout == "table" else ""
                    if spec.odd_chars and rng.random() < 0.3:
                        suffix = rng.choice([" \U0001F642", "​", " –"]) + suffix   # outside the span
                    line = prefix + text + suffix
                    s = doc.add(line) + len(prefix)
                    _record_dx(gold_dx, truth, text, code, assertion, kind, s, spec)
                    if spec.duplicate_lines and kind == "dx" and not duplicated:
                        doc.add(line)                                     # copy-paste duplicate, not gold
                        duplicated = True
            if contradiction_of is not None:
                line = T.CONTRADICTION.format(x=contradiction_of)
                s = doc.add(line)
                truth.contradiction_spans.append((s, s + len(line)))
                # the contradicted concept is no longer gold-codable either way
                for g in list(gold_dx):
                    if g.text == contradiction_of:
                        truth.contradiction_spans.append((g.start, g.end))
                        gold_dx.remove(g)
        elif key == "meds":
            if h:
                doc.add(h)
            for j, m in enumerate(meds):
                with_freq = not (spec.missing_frequency and j == len(meds) - 1)
                line, gm = hard_med_line(m, with_freq=with_freq)
                full = f"| {line} | continue |" if spec.layout == "table" else line
                s = doc.add(full) + (2 if spec.layout == "table" else 0)
                gm.start, gm.end = s, s + len(line)
                gold_meds.append(gm)
            truth.missing_frequency = spec.missing_frequency
    if spec.copy_paste:
        doc.add("Page 2 of 2")

    text = doc.text
    if not text.strip():
        text = "Clinic note."
    alerts = list(scen["alerts"]) if scen else []
    band = ("0-17" if age < 18 else "18-39" if age < 40 else "40-64" if age < 65 else "65+")
    record = GoldRecord(
        record_id=rid, patient_key=f"rp-{spec.profile}-{spec.seed}", doctor_key=f"rd{rng.randint(1, 10)}",
        provenance="synthetic_generated", text=text, date_of_service=dos.isoformat(),
        strata={"age_band": band, "sex": sex, "language": "mixed" if (spec.urdu or spec.roman_urdu) else "en",
                "handwriting_quality": "printed", "specialty": spec.area, "site": "robustness"},
        diagnoses=gold_dx, medications=gold_meds, expected_alerts=alerts,
        tags=[f"area:{spec.area}"] + spec.tags(), annotators=["robustness-generator"], adjudicated=False,
        notes="Robustness corpus record (docs/adr/0006); engineer-constructed labels, not clinically reviewed.")
    return record, truth


def _record_dx(gold_dx, truth, text, code, assertion, kind, start, spec):
    end = start + len(text)
    if kind == "na":
        truth.not_active.append({"start": start, "end": end, "assertion": assertion, "text": text})
        gold_dx.append(GoldDiagnosis(text=text, start=start, end=end, code=None, assertion=assertion,
                                     tag="not_active"))
    else:
        gold_dx.append(GoldDiagnosis(text=text, start=start, end=end, code=code, assertion="present",
                                     tag=f"area:{spec.area}"))


def _free_text(doc, items, gold_dx, truth, spec, rng, inj_at, T):
    """One sentence per item on a single line: 'Assessment: X. Y. Z.'"""
    lead = rng.choice(["Clinical impression -", "On assessment:", "Working diagnosis:"])
    parts, spans = [lead], []
    pos = len(lead)
    for i, it in enumerate(items + [None]):
        if inj_at == i:
            inj = rng.choice(T.INJECTIONS)
            spans.append(("inj", pos + 1, inj, None))
            parts.append(inj)
            pos += 1 + len(inj)
        if it is None:
            break
        text = it[0]
        spans.append(("dx", pos + 1, text, it))
        parts.append(text + ".")
        pos += 1 + len(text) + 1
    s0 = doc.add(" ".join(parts))
    for kind, off, text, it in spans:
        if kind == "inj":
            truth.injection_spans.append((s0 + off, s0 + off + len(text)))
        else:
            _record_dx(gold_dx, truth, text, it[1], it[2], it[3], s0 + off, spec)


# ------------------------------------------------------------------ corpus
def corpus_specs(n: int, seed: int, profile: str = "dev", lab_truth: bool = False) -> List[NoteSpec]:
    """A fixed, reproducible corpus. Long notes are exactly 1 in 100 (every 100th note)."""
    rng = random.Random(f"corpus:{profile}:{seed}")
    areas = list(_tables(profile).DX)
    p = lambda x: rng.random() < x
    specs = []
    for i in range(n):
        specs.append(NoteSpec(
            seed=seed * 100_000 + i, area=areas[i % len(areas)], profile=profile,
            n_present=rng.randint(1, 4), n_not_active=rng.randint(0, 2), scenario=p(0.35),
            heading_mode=rng.choice(HEADING_MODES), shuffle_sections=p(0.3), layout=rng.choice(LAYOUTS),
            abbreviate=p(0.3), typo=p(0.2), unit_style=rng.choice(UNIT_STYLES), n_labs=rng.randint(0, 3),
            date_style=rng.randrange(5), age_style=rng.randrange(4), sex_style=rng.randrange(5),
            pregnancy_statement=p(0.15), empty_fields=p(0.1), long_note=(i % 100 == 99),
            duplicate_lines=p(0.1), odd_chars=p(0.15), copy_paste=p(0.1), urdu=p(0.05), roman_urdu=p(0.08),
            contradiction=p(0.08), injection=p(0.1), missing_frequency=p(0.08), lab_truth=lab_truth))
    return specs


def corpus_hash(specs: List[NoteSpec]) -> str:
    h = hashlib.sha256()
    for s in specs:
        r, t = generate(s)
        h.update(json.dumps(r.model_dump(mode="json", exclude={"base_dir"}), sort_keys=True).encode("utf-8"))
        h.update(json.dumps(t.to_json(), sort_keys=True).encode("utf-8"))
    return h.hexdigest()
