"""
ICD-10-CM builder (B1) - official CDC/NCHS release files.

Inputs (read straight from the zips, nothing extracted):
- icd10cm-table-and-index-YYYY.zip : tabular XML (hierarchy, inclusion terms, Excludes1/2,
  Includes, Code first, Use additional code, Code also, 7th-character definitions) and
  the Alphabetic Index XML.
- icd10cm-code-descriptions-YYYY.zip : order file (every code incl. 7th-character codes,
  with the official HIPAA-valid/billable flag) and the order addenda (change log).

Output: one SQLite store per edition. All conventions come from the source XML; nothing
is hand-written.
"""

import io
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from src.terminology.ingest.common import fresh_db, finalize_db, now_iso, source_record

NOTE_KINDS = {
    "inclusionTerm": "inclusion",
    "includes": "includes",
    "excludes1": "excludes1",
    "excludes2": "excludes2",
    "useAdditionalCode": "use_additional",
    "codeFirst": "code_first",
    "codeAlso": "code_also",
    "notes": "note",
    "sevenChrNote": "seventh_note",
}

# Code references inside note text: "(E10.-)", "(N18.1-N18.6)", "(A00-B99)", "E11.22"
_CODE = r"[A-Z][0-9][0-9A-Z](?:\.[0-9A-Z]{1,4})?"
_REF = re.compile(rf"(?<![A-Za-z0-9])({_CODE})(\.?-)?(?:\s*-\s*({_CODE})(\.?-)?)?(?![A-Za-z0-9])")


def dotted(code: str) -> str:
    code = code.strip().upper().replace(".", "")
    return code if len(code) <= 3 else f"{code[:3]}.{code[3:]}"


def parse_refs(text: str) -> List[Dict[str, str]]:
    """Code references in a note. Each is {'from': X, 'to': Y} (inclusive, dotless prefixes)."""
    refs = []
    for m in _REF.finditer(text):
        a, b = m.group(1), m.group(3)
        if b:
            refs.append({"from": a.replace(".", ""), "to": b.replace(".", "")})
        else:
            refs.append({"from": a.replace(".", ""), "to": a.replace(".", "")})
    return refs


_LATERALITY = [
    ("bilateral", re.compile(r"\bbilateral\b", re.I)),
    ("right", re.compile(r"\bright\b", re.I)),
    ("left", re.compile(r"\bleft\b", re.I)),
    ("unspecified", re.compile(r"\bunspecified\s+(?:side|eye|ear|kidney|lung|limb|arm|leg|hand|foot|knee|hip|shoulder|elbow|wrist|ankle)\b", re.I)),
]


def laterality(title: str) -> Optional[str]:
    for name, pat in _LATERALITY:
        if pat.search(title):
            return name
    return None


def _find(z: zipfile.ZipFile, pattern: str) -> str:
    rx = re.compile(pattern, re.I)
    names = [n for n in z.namelist() if rx.search(n.rsplit("/", 1)[-1])]
    if not names:
        raise FileNotFoundError(f"No member matching {pattern} in {z.filename}")
    return sorted(names, key=len)[0]


def _text(el: Optional[ET.Element]) -> str:
    if el is None:
        return ""
    return " ".join("".join(el.itertext()).split())


# --------------------------------------------------------------------------- tabular
def parse_tabular(xml_bytes: bytes):
    """
    Yields ('chapter', id, title), ('section', id, title, chapter),
    ('diag', code, title, parent, chapter, section, depth, seventh_def_json),
    ('note', scope, kind, text).
    7th-character definitions are inherited by descendant diags.
    """
    root = ET.fromstring(xml_bytes)  # expat: no external entities resolved
    for ch in root.findall("chapter"):
        ch_id = _text(ch.find("name"))
        yield ("chapter", ch_id, _text(ch.find("desc")))
        for tag, kind in NOTE_KINDS.items():
            for n in ch.findall(f"{tag}/note"):
                yield ("note", f"CH:{ch_id}", kind, _text(n))
        for sec in ch.findall("section"):
            sec_id = sec.get("id", "")
            yield ("section", sec_id, _text(sec.find("desc")), ch_id)
            for tag, kind in NOTE_KINDS.items():
                for n in sec.findall(f"{tag}/note"):
                    yield ("note", f"SEC:{sec_id}", kind, _text(n))
            stack: List[Tuple[ET.Element, Optional[str], int, Optional[Dict[str, str]]]] = [
                (d, None, 1, None) for d in reversed(sec.findall("diag"))]
            while stack:
                d, parent, depth, inherited7 = stack.pop()
                code = _text(d.find("name"))
                seven = d.find("sevenChrDef")
                seven_def = ({e.get("char"): _text(e) for e in seven.findall("extension")}
                             if seven is not None else inherited7)
                yield ("diag", code, _text(d.find("desc")), parent, ch_id, sec_id, depth,
                       json.dumps(seven_def) if seven_def else None)
                for tag, kind in NOTE_KINDS.items():
                    for n in d.findall(f"{tag}/note"):
                        yield ("note", code, kind, _text(n))
                for child in reversed(d.findall("diag")):
                    stack.append((child, code, depth + 1, seven_def))


# --------------------------------------------------------------------------- index
def _title_parts(t: Optional[ET.Element], is_main: bool) -> Tuple[str, str, str]:
    """
    (display, essential, optional) for an index title. Nonessential modifiers (<nemod>, shown
    in parentheses) are optional; for a main term, variants after the first comma
    ("Diabetes, diabetic") are optional too.
    """
    if t is None:
        return "", "", ""
    essential = [t.text or ""]
    optional = []
    for child in t:
        if child.tag == "nemod":
            optional.append("".join(child.itertext()))
        else:
            essential.append("".join(child.itertext()))
        essential.append(child.tail or "")
    ess = " ".join(" ".join(essential).split())
    if is_main and "," in ess:
        head, rest = ess.split(",", 1)
        ess, optional = head, optional + [rest]
    display = " ".join("".join(t.itertext()).split())
    return display, ess, " ".join(" ".join(optional).split())


def parse_index(xml_bytes: bytes) -> Iterator[Tuple[str, str, str, str, int]]:
    """Yields (display_path, essential_path, optional_words, code, complete) for each coded index entry."""
    root = ET.fromstring(xml_bytes)

    def walk(el: ET.Element, disp: List[str], ess: List[str], opt: List[str], is_main: bool):
        d, e, o = _title_parts(el.find("title"), is_main)
        disp, ess, opt = disp + [d], ess + [e], opt + [o]
        for c in el.findall("code"):
            raw = _text(c).strip()
            if raw:
                complete = 0 if raw.endswith("-") else 1
                yield (" > ".join(x for x in disp if x), " ".join(x for x in ess if x),
                       " ".join(x for x in opt if x), dotted(raw.rstrip(".-")), complete)
        for sub in el.findall("term"):
            yield from walk(sub, disp, ess, opt, False)

    for letter in root.findall("letter"):
        for mt in letter.findall("mainTerm"):
            yield from walk(mt, [], [], [], True)


# --------------------------------------------------------------------------- order file
def parse_order(lines: List[str]) -> Iterator[Tuple[str, int, str, str]]:
    """Order file fixed width: order(5) code(7) billable(1) short(60) long. Yields (code, billable, short, long)."""
    for line in lines:
        if len(line) < 16 or not line[:5].strip().isdigit():
            continue
        code = line[6:13].strip()
        billable = int(line[14])
        short = line[16:76].strip()
        long_ = line[77:].strip()
        yield dotted(code), billable, short, long_


def parse_order_addenda(lines: List[str]) -> Iterator[Tuple[str, str, str]]:
    """
    Order addenda lines: '<Action>:  <billable> <code>  <short title (60)> <long title>',
    e.g. 'Add:         1 C7831   Secondary malignant neoplasm of larynx ...'.
    Yields (action, code, long_title).
    """
    rx = re.compile(r"^\s*(Add|Delete|Revise from|Revise to|Revise)\s*:\s*([01])\s+([A-Z0-9]{3,7})\s+(.*)$", re.I)
    for line in lines:
        m = rx.match(line)
        if not m:
            continue
        titles = m.group(4)
        long_title = titles[61:].strip() if len(titles) > 61 else titles.strip()
        yield m.group(1).lower(), dotted(m.group(3)), long_title


# --------------------------------------------------------------------------- build
SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE chapters (id TEXT PRIMARY KEY, title TEXT);
CREATE TABLE sections (id TEXT PRIMARY KEY, title TEXT, chapter TEXT);
CREATE TABLE codes (
  code TEXT PRIMARY KEY, code_nodot TEXT, title TEXT, short_title TEXT,
  billable INTEGER, in_tabular INTEGER, tabular_code TEXT, parent TEXT,
  chapter TEXT, section TEXT, depth INTEGER, laterality TEXT,
  seventh_def TEXT, seventh_char TEXT
);
CREATE INDEX codes_nodot ON codes(code_nodot);
CREATE TABLE notes (scope TEXT, kind TEXT, text TEXT, refs TEXT);
CREATE INDEX notes_scope ON notes(scope);
CREATE TABLE index_terms (id INTEGER PRIMARY KEY, term TEXT, essential TEXT, optional TEXT, code TEXT, complete INTEGER);
CREATE INDEX index_code ON index_terms(code);
CREATE INDEX index_ess ON index_terms(essential COLLATE NOCASE);
CREATE TABLE addenda (action TEXT, code TEXT, title TEXT);
CREATE VIRTUAL TABLE search_fts USING fts5(code UNINDEXED, kind UNINDEXED, ref UNINDEXED, text, tokenize='porter unicode61');
"""


def build(table_index_zip: Path, descriptions_zip: Path, out_db: Path, edition: str,
          effective_from: str, effective_to: str, jurisdiction: str = "US",
          addenda_zip: Optional[Path] = None) -> Dict:
    zt = zipfile.ZipFile(table_index_zip)
    zd = zipfile.ZipFile(descriptions_zip)
    tab_name = _find(zt, r"tabular.*\.xml$")
    idx_name = _find(zt, r"^icd10cm[-_]index.*\.xml$")
    order_name = _find(zd, r"^icd10cm-order-(?!addenda).*\.txt$")
    try:
        order_add_name = _find(zd, r"^icd10cm-order-addenda.*\.txt$")
    except FileNotFoundError:
        order_add_name = None

    conn = fresh_db(out_db)
    conn.executescript(SCHEMA)

    tab_codes: Dict[str, Tuple] = {}
    n_notes = 0
    for item in parse_tabular(zt.read(tab_name)):
        if item[0] == "chapter":
            conn.execute("INSERT INTO chapters VALUES (?,?)", item[1:])
        elif item[0] == "section":
            conn.execute("INSERT INTO sections VALUES (?,?,?)", item[1:])
        elif item[0] == "diag":
            _, code, title, parent, ch, sec, depth, seven = item
            tab_codes[code] = (title, parent, ch, sec, depth, seven)
        else:
            _, scope, kind, text = item
            conn.execute("INSERT INTO notes VALUES (?,?,?,?)", (scope, kind, text, json.dumps(parse_refs(text))))
            n_notes += 1
            if kind == "inclusion" and not scope.startswith(("CH:", "SEC:")):
                conn.execute("INSERT INTO search_fts VALUES (?,?,?,?)", (scope, "inclusion", None, text))

    with zd.open(order_name) as f:
        order_lines = io.TextIOWrapper(f, encoding="latin-1").read().splitlines()

    n_codes = n_billable = 0
    all_codes = set()
    rows = []
    for code, billable, short, long_ in parse_order(order_lines):
        all_codes.add(code)
        rows.append((code, billable, short, long_))
    for code, billable, short, long_ in rows:
        tab = tab_codes.get(code)
        tabular_code, seventh_char = code, None
        if tab is None:
            # 7th-character code: owning tabular diag is the code with the 7th char (and X
            # placeholders) removed, e.g. S52.521A -> S52.521, T36.0X1A -> T36.0X1.
            base = code[:-1].rstrip("X").rstrip(".")
            while base and base not in tab_codes:
                base = base[:-1].rstrip("X").rstrip(".")
            tabular_code = base or None
            seventh_char = code[-1]
            tab_base = tab_codes.get(tabular_code) if tabular_code else None
            parent = tabular_code
            ch, sec, depth, seven = (tab_base[2], tab_base[3], tab_base[4] + 1, tab_base[5]) if tab_base else (None, None, None, None)
        else:
            _, parent, ch, sec, depth, seven = tab
        conn.execute(
            "INSERT INTO codes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, code.replace(".", ""), long_, short, billable, 1 if tab else 0, tabular_code, parent,
             ch, sec, depth, laterality(long_), seven, seventh_char))
        conn.execute("INSERT INTO search_fts VALUES (?,?,?,?)", (code, "title", None, long_))
        n_codes += 1
        n_billable += billable

    # Tabular-only codes missing from the order file (should not happen) are kept as headers.
    for code, (title, parent, ch, sec, depth, seven) in tab_codes.items():
        if code not in all_codes:
            conn.execute("INSERT INTO codes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (code, code.replace(".", ""), title, title, 0, 1, code, parent, ch, sec, depth,
                          laterality(title), seven, None))
            conn.execute("INSERT INTO search_fts VALUES (?,?,?,?)", (code, "title", None, title))

    n_index = 0
    for term, essential, optional, code, complete in parse_index(zt.read(idx_name)):
        cur = conn.execute("INSERT INTO index_terms (term, essential, optional, code, complete) VALUES (?,?,?,?,?)",
                           (term, essential, optional, code, complete))
        if code in all_codes or code in tab_codes:
            conn.execute("INSERT INTO search_fts VALUES (?,?,?,?)", (code, "index", cur.lastrowid, f"{essential} {optional}"))
        n_index += 1

    n_add = 0
    if order_add_name:
        with zd.open(order_add_name) as f:
            add_lines = io.TextIOWrapper(f, encoding="latin-1").read().splitlines()
        for action, code, title in parse_order_addenda(add_lines):
            conn.execute("INSERT INTO addenda VALUES (?,?,?)", (action, code, title))
            n_add += 1

    sources = [source_record(table_index_zip), source_record(descriptions_zip)]
    if addenda_zip:
        sources.append(source_record(addenda_zip))
    meta = {
        "code_system": "ICD-10-CM", "edition": edition, "effective_from": effective_from,
        "effective_to": effective_to, "jurisdiction": jurisdiction, "built_at": now_iso(),
        "sources": sources,
        "members": {"tabular": tab_name, "index": idx_name, "order": order_name, "order_addenda": order_add_name},
        "counts": {"codes": n_codes, "billable": n_billable, "tabular_diags": len(tab_codes), "notes": n_notes,
                   "index_entries": n_index, "addenda_changes": n_add},
        "not_loaded": ["neoplasm table", "table of drugs and chemicals", "external cause index"],
    }
    for k, v in meta.items():
        conn.execute("INSERT INTO meta VALUES (?,?)", (k, json.dumps(v)))
    finalize_db(conn, out_db)
    meta["db"] = out_db.name
    return meta


if __name__ == "__main__":  # pragma: no cover - manual use; normally via `python -m src.terminology.ingest`
    print(json.dumps(build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]), indent=2))
