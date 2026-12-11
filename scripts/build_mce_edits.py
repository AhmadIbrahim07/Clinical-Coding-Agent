"""
Build data/coding/mce_edits.json: the age and sex code edits used by src/coding/plausibility.py (RB-17).

    python scripts/build_mce_edits.py            # writes data/coding/mce_edits.json and prints a summary

Sources (official CMS / CDC files under data/raw, git-ignored; sha256 recorded in the output):
- Age edits: CMS Definitions of Medicare Code Edits v44 (FY2027), section 4 "Age conflict":
  newborn (age 0), pediatric (0-17), maternity (9-64), adult (15-124).
  https://www.cms.gov/files/zip/fy2027-fr-definition-mce-v44.zip
- Sex edits: CMS deactivated the MCE sex-conflict edit on 10/01/2024; v44 carries no sex lists. The last
  official lists are MCE v41.1 (FY2024, April 2024), section 5 "Sex conflict": diagnoses for females /
  males only. https://www.cms.gov/files/zip/definition-medicare-code-edits-v411.zip
  Mapped to FY2027: a v41.1 code still valid in FY2027 keeps its edit. A FY2027 code that did not exist in
  FY2024 (April 2024 code set, https://www.cms.gov/files/zip/2024-code-descriptions-tabular-order-updated-02/01/2024.zip)
  inherits an edit only when EVERY FY2024 billable code of its 3-character category had that edit
  (derived from tabular structure; no hand-written code list).
- Newborn record codes: the FY2027 ICD-10-CM tabular Chapter 16 note ("for use on newborn records only")
  adds P00-P96, which the MCE newborn list does not carry. Official Guidelines I.C.16.a.4 (a condition that
  originated in the perinatal period may be coded throughout life) is applied in plausibility.py.
A non-billable FY2027 code (category / subcategory) carries an edit when all its billable descendants do.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
MCE44 = RAW / "cms_mce" / "fy2027" / "fy2027-fr-definition-mce-v44.zip"
MCE41 = RAW / "cms_mce" / "fy2024_v41_1" / "definition-medicare-code-edits-v411.zip"
ICD24 = RAW / "icd10cm" / "fy2024-apr" / "2024-code-descriptions-tabular-order.zip"
STORE = ROOT / "data" / "build" / "icd10cm_fy2027.sqlite"
OUT = ROOT / "data" / "coding" / "mce_edits.json"

URLS = {
    "mce_v44": "https://www.cms.gov/files/zip/fy2027-fr-definition-mce-v44.zip",
    "mce_v41_1": "https://www.cms.gov/files/zip/definition-medicare-code-edits-v411.zip",
    "icd10cm_fy2024_apr": "https://www.cms.gov/files/zip/2024-code-descriptions-tabular-order-updated-02/01/2024.zip",
}
CODE_LINE = re.compile(r"^([A-Z][0-9A-Z]{2,6})\t")
HEADING = re.compile(r"^(?:[A-Z]|\d{1,2})\. \S")
AGE_SECTIONS = {   # heading prefix -> (edit id, min age, max age), bands as stated in the MCE text
    "A. Perinatal/Newborn diagnoses": ("newborn", 0, 0),
    "B. Pediatric diagnoses (age 0 through 17)": ("pediatric", 0, 17),
    "C. Maternity diagnoses (age 9 through 64)": ("maternity", 9, 64),
    "D. Adult diagnoses (age 15 through 124)": ("adult", 15, 124),
}
SEX_SECTIONS = {"A. Diagnoses for females only": "F", "C. Diagnoses for males only": "M"}


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def mce_text(zip_path: Path) -> list:
    z = zipfile.ZipFile(zip_path)
    name = next(n for n in z.namelist() if n.lower().endswith(".txt"))
    return z.read(name).decode("cp1252").splitlines()


def sections(lines: list, wanted) -> dict:
    """Code lists under each wanted heading. Table-of-contents lines end in a tab + page number and are
    skipped; the body heading is the one without it. A list ends at the next heading."""
    out, cur = {}, None
    for line in lines:
        if HEADING.match(line) and not re.search(r"\t\d+\s*$", line):
            cur = next((w for w in wanted if line.startswith(w)), None)
            if cur:
                out.setdefault(cur, [])
            continue
        m = CODE_LINE.match(line)
        if cur and m:
            out[cur].append(m.group(1))
    return out


def fy2024_codes() -> dict:
    z = zipfile.ZipFile(ICD24)
    lines = z.read("icd10cm_order_2024.txt").decode("latin-1").splitlines()
    codes = {}
    for line in lines:
        if len(line) < 16 or not line[:5].strip().isdigit():
            continue
        codes[line[6:13].strip()] = int(line[14])
    return codes


def main() -> int:
    for p in (MCE44, MCE41, ICD24, STORE):
        if not p.exists():
            print(f"missing source: {p}", file=sys.stderr)
            return 1
    db = sqlite3.connect(f"file:{STORE.as_posix()}?mode=ro", uri=True)
    fy27 = {nd: (code, bool(b), ch) for code, nd, b, ch in
            db.execute("select code, code_nodot, billable, chapter from codes")}
    dotted = {nd: v[0] for nd, v in fy27.items()}
    billable27 = {nd for nd, v in fy27.items() if v[1]}
    ch16_note = db.execute("select text from notes where scope='CH:16' and lower(text) like '%newborn records only%'").fetchone()
    if not ch16_note:
        print("FY2027 tabular Chapter 16 newborn-records note not found", file=sys.stderr)
        return 1
    report = {}

    # ---- age (v44, FY2027 code set)
    sec44 = sections(mce_text(MCE44), AGE_SECTIONS)
    age = {}
    for head, (eid, lo, hi) in AGE_SECTIONS.items():
        raw = sec44.get(head, [])
        if not raw:
            print(f"MCE v44 section not found or empty: {head}", file=sys.stderr)
            return 1
        unknown = sorted(c for c in raw if c not in fy27)
        age[eid] = {"min_age_years": lo, "max_age_years": hi, "source": f"CMS MCE v44 section 4 '{head}'",
                    "codes": set(c for c in raw if c in fy27)}
        report[f"age.{eid}"] = {"mce_codes": len(raw), "not_in_fy2027": len(unknown), "not_in_fy2027_examples": unknown[:10]}
    ch16 = {nd for nd, v in fy27.items() if v[2] == "16"}
    age["newborn_record"] = {"min_age_years": 0, "max_age_years": 0, "perinatal_origin_exception": True,
                             "source": f"ICD-10-CM FY2027 tabular Chapter 16 note: '{ch16_note[0]}'",
                             "codes": ch16}
    report["age.newborn_record"] = {"tabular_codes": len(ch16)}

    # ---- sex (v41.1 mapped to FY2027, with tabular inheritance for codes new since FY2024)
    sec41 = sections(mce_text(MCE41), SEX_SECTIONS)
    c24 = fy2024_codes()
    bill24_by_cat = defaultdict(set)
    for c, b in c24.items():
        if b:
            bill24_by_cat[c[:3]].add(c)
    sex = {}
    for head, s in SEX_SECTIONS.items():
        raw = set(sec41.get(head, []))
        if not raw:
            print(f"MCE v41.1 section not found or empty: {head}", file=sys.stderr)
            return 1
        kept = {c for c in raw if c in fy27}
        dropped = sorted(raw - kept)
        inherited = set()
        for nd in billable27:
            if nd in c24 or nd in kept:
                continue
            old = bill24_by_cat.get(nd[:3])
            if old and old <= raw:
                inherited.add(nd)
        sex[s] = {"mce": kept, "inherited": inherited}
        report[f"sex.{s}"] = {"mce_v41_1_codes": len(raw), "still_valid_fy2027": len(kept),
                              "deleted_since_fy2024": len(dropped), "deleted_examples": dropped[:10],
                              "inherited_new_codes": len(inherited),
                              "inherited_examples": sorted(dotted[c] for c in inherited)[:15]}

    # ---- non-billable parents: an edit when every billable descendant has it
    kids_total = defaultdict(int)
    for k in billable27:
        for n in range(3, len(k)):
            kids_total[k[:n]] += 1

    def close_over_parents(codes: set) -> set:
        hit = defaultdict(int)
        for k in codes:
            if k in billable27:
                for n in range(3, len(k)):
                    hit[k[:n]] += 1
        parents = {p for p, n in hit.items() if p in fy27 and not fy27[p][1] and n == kids_total[p]}
        return set(codes) | parents

    def finish(codes: set) -> list:
        return sorted(dotted[c] for c in close_over_parents(codes))

    data = {
        "_meta": {
            "description": "Age and sex code edits for ICD-10-CM FY2027 candidates (src/coding/plausibility.py, RB-17). "
                           "A conflict never recodes: the selected code is withheld and the diagnosis is flagged for review.",
            "built_by": "scripts/build_mce_edits.py",
            "sources": {
                "mce_v44": {"url": URLS["mce_v44"], "sha256": sha256(MCE44), "used_for": "age edits (FY2027)"},
                "mce_v41_1": {"url": URLS["mce_v41_1"], "sha256": sha256(MCE41),
                              "used_for": "sex edits (last official MCE sex lists; CMS deactivated the sex-conflict edit on 10/01/2024)"},
                "icd10cm_fy2024_apr": {"url": URLS["icd10cm_fy2024_apr"], "sha256": sha256(ICD24),
                                       "used_for": "which FY2027 codes are new since the v41.1 lists"},
                "icd10cm_fy2027_tabular": {"store": "data/build/icd10cm_fy2027.sqlite",
                                           "used_for": "valid codes, category structure, Chapter 16 newborn-records note"},
            },
            "sex_inheritance_rule": "A FY2027 billable code absent from the FY2024 code set inherits a sex edit only when "
                                    "every FY2024 billable code of its 3-character category had that edit.",
            "perinatal_origin_exception": "Official Guidelines I.C.16.a.4: a Chapter 16 code stays when the documented "
                                          "diagnosis states a perinatal origin.",
            "report": report,
        },
        "age": {k: dict({kk: vv for kk, vv in v.items() if kk != "codes"}, codes=finish(v["codes"])) for k, v in age.items()},
        "sex": {s: {"source": "CMS MCE v41.1 section 5 (mapped to FY2027)", "codes": finish(v["mce"] | v["inherited"]),
                    "inherited_from_category": sorted(dotted[c] for c in v["inherited"])}
                for s, v in sex.items()},
    }
    OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    for k, v in data["age"].items():
        print(f"age.{k}: {len(v['codes'])} codes (incl. parents)")
    for k, v in data["sex"].items():
        print(f"sex.{k}: {len(v['codes'])} codes (incl. parents), inherited {len(v['inherited_from_category'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
