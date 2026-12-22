"""
Structured inputs (F1; BR-001, BR-040, FR-101): HL7 v2, FHIR R4 JSON and DOCX.

Each input is rendered into a plain clinical note that then goes through the normal pipeline,
so section detection, assertion handling, evidence spans and safety checks are unchanged and
every suggestion still points at text the reviewer can see. The rendering is deterministic:

- Demographics become "Age: N years" / "Sex: X" lines. The age is derived from the date of birth
  and the date of service; names, addresses and the date of birth itself never enter the text.
- Identifiers (MRN, encounter, date of service) go to the document record, not the text.
- Nothing is fetched: a FHIR attachment given only as a URL is refused (no SSRF, no remote PHI).
- Document text stays untrusted data; prompt-injection screening runs later as for any note.

Supported:
- HL7 v2.x: ORU / MDM narrative (OBX TX/FT/ST, NM/SN results), ORM (ORC + RXO + RXR) and RDE (RXE)
  pharmacy orders, DG1 diagnoses, AL1 allergies, PID sex / birth date, PV1 visit number, admit date.
  Optional MLLP framing (0x0B ... 0x1C 0x0D) is stripped.
- FHIR R4 JSON: DocumentReference with an inline text/plain attachment, or a Bundle holding one
  DocumentReference or a Composition (section narratives), plus an optional Patient.
- DOCX: paragraphs and tables in document order. Macro-enabled files and zip bombs are refused.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from typing import Dict, List, Optional

MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024          # DOCX zip-bomb guard
STRUCTURED_KINDS = ("hl7v2", "fhir", "docx")
PATIENT_REF_MAX = 128              # documents.patient_ref / encounter_ref are String(128) (RB-58)


class IngestError(ValueError):
    """`code` is a short, non-sensitive reason (it becomes the document status)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class ConvertedDocument:
    text: str
    metadata: Dict[str, Optional[str]] = field(default_factory=dict)


def identifier_too_long(metadata: Dict[str, Optional[str]], **given: Optional[str]) -> Optional[str]:
    """The first of patient_ref / encounter_ref in a message that is too long to store and that the submitter did
    not give (the submitter's value replaces it), or None. Refused, never truncated."""
    for k in ("patient_ref", "encounter_ref"):
        if not given.get(k) and len(metadata.get(k) or "") > PATIENT_REF_MAX:
            return k
    return None


# ------------------------------------------------------------------ detection
def _strip_mllp(data: bytes) -> bytes:
    data = data.lstrip(b"\x0b")
    return data.rstrip(b"\r\n\x1c")


def sniff_structured(data: bytes) -> Optional[str]:
    """hl7v2 | fhir | docx, "" for a ZIP that is not an acceptable DOCX, or None (not structured)."""
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = set(z.namelist())
                if "word/document.xml" not in names or any(n.lower().endswith("vbaproject.bin") for n in names):
                    return ""
                ctypes = z.read("[Content_Types].xml").decode("utf-8", "replace").lower()
                if "macroenabled" in ctypes:
                    return ""
            return "docx"
        except (zipfile.BadZipFile, KeyError):
            return ""
    head = _strip_mllp(data[:16]).lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"MSH") and len(head) > 4:
        return "hl7v2"
    if head.startswith(b"{"):
        try:
            obj = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            return None
        if isinstance(obj, dict) and isinstance(obj.get("resourceType"), str):
            return "fhir"
    return None


def convert(kind: str, data: bytes) -> ConvertedDocument:
    if kind == "hl7v2":
        return _hl7(data)
    if kind == "fhir":
        return _fhir(data)
    if kind == "docx":
        return _docx(data)
    raise IngestError("unsupported_format")


# ------------------------------------------------------------------ shared helpers
def _iso_date(v: Optional[str]) -> Optional[str]:
    """HL7 TS (YYYYMMDD[HHMM...]) or FHIR date/dateTime -> YYYY-MM-DD, or None."""
    if not v:
        return None
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})", v.strip())
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return None


def _age(birth: Optional[str], on: Optional[str]) -> Optional[int]:
    b, d = _iso_date(birth), _iso_date(on)
    if not b or not d:
        return None
    bd, dd = date.fromisoformat(b), date.fromisoformat(d)
    years = dd.year - bd.year - ((dd.month, dd.day) < (bd.month, bd.day))
    return years if 0 <= years <= 130 else None


def _demographics(age: Optional[int], sex: Optional[str]) -> List[str]:
    lines = []
    if age is not None:
        lines.append(f"Age: {age} years")
    if sex:
        lines.append(f"Sex: {sex}")
    return lines


def _clean_lines(text: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: List[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


# ------------------------------------------------------------------ HL7 v2
class _HL7:
    def __init__(self, data: bytes):
        raw = _strip_mllp(data).decode("utf-8", "replace").lstrip("\ufeff \t\r\n")
        if not raw.startswith("MSH") or len(raw) < 8:
            raise IngestError("malformed_message")
        self.fs = raw[3]
        enc = raw[4:8]
        self.cs, self.rs, self.esc, self.ss = (enc + "^~\\&"[len(enc):])[:4]
        self.segments = [s for s in re.split(r"\r\n|\r|\n", raw) if s.strip()]

    def seg(self, name: str) -> List[List[str]]:
        out = []
        for s in self.segments:
            if s.startswith(name + self.fs) or s == name:
                fields = s.split(self.fs)
                if name == "MSH":               # MSH-1 is the separator itself
                    fields = ["MSH", self.fs] + fields[1:]
                out.append(fields)
        return out

    @staticmethod
    def field(fields: List[str], n: int) -> str:
        return fields[n] if len(fields) > n else ""

    def comp(self, value: str, n: int) -> str:
        """1-based component of the first repetition."""
        parts = value.split(self.rs)[0].split(self.cs)
        return parts[n - 1] if len(parts) >= n else ""

    def unescape(self, s: str) -> str:
        e = re.escape(self.esc)

        def rep(m):
            code = m.group(1)
            table = {"F": self.fs, "S": self.cs, "T": self.ss, "R": self.rs, "E": self.esc, ".br": "\n"}
            if code in table:
                return table[code]
            if code.startswith("X"):
                try:
                    return bytes.fromhex(code[1:]).decode("utf-8", "replace")
                except ValueError:
                    return ""
            return ""                           # formatting commands (.sp, .in, H, N ...) dropped
        return re.sub(e + r"(\.br|[FSTRE]|X[0-9A-Fa-f]+|\.[a-z]{2}[+-]?\d*|[HN])" + e, rep, s)

    def text(self, value: str, n: int = 2) -> str:
        """Display text of a CE/CWE value (component n, falling back to the identifier)."""
        return self.unescape(self.comp(value, n) or self.comp(value, 1)).strip()


_SEX = {"F": "Female", "M": "Male"}


def _hl7(data: bytes) -> ConvertedDocument:
    m = _HL7(data)
    msh = m.seg("MSH")[0]
    msg_type = m.field(msh, 9).replace(m.cs, "^").split(m.rs)[0]
    msg_type = "^".join(msg_type.split("^")[:2])
    pid = (m.seg("PID") or [[]])[0]
    pv1 = (m.seg("PV1") or [[]])[0]

    dos = (_iso_date(m.field(pv1, 44)) or _first_date(m, [("TXA", 4), ("OBR", 7), ("ORC", 9)])
           or _iso_date(m.field(msh, 7)))
    age = _age(m.field(pid, 7), dos)
    sex = _SEX.get(m.field(pid, 8).strip().upper()[:1])

    lines = _demographics(age, sex)
    allergies = [m.text(m.field(a, 3)) for a in m.seg("AL1")]
    allergies = [a for a in allergies if a]
    if allergies:
        lines.append("Allergies: " + ", ".join(allergies))
    dx = [m.text(m.field(d, 3)) for d in m.seg("DG1")]
    dx = [d for d in dx if d and re.search(r"[A-Za-z]{3,}", d)]   # a bare code is not a documented diagnosis
    if dx:
        lines += ["Diagnosis:"] + dx

    rx = _hl7_orders(m)
    if rx:
        lines += ["Rx:"] + rx

    narrative, results = [], []
    for obx in m.seg("OBX"):
        vtype = m.field(obx, 2).strip().upper()
        label = m.text(m.field(obx, 3))
        values = [m.unescape(v) for v in m.field(obx, 5).split(m.rs)]
        if vtype in ("TX", "FT", "ST"):
            narrative.append("\n".join(v for v in values if v.strip()))
        elif vtype in ("NM", "SN") and label:
            val = values[0].replace(m.cs, "").strip() if values else ""
            unit = m.comp(m.field(obx, 6), 1).strip()
            if val:
                results.append(f"{label}: {val}" + (f" {unit}" if unit else ""))
    lines +=[n for n in narrative if n.strip()]
    lines += results

    clinical = [ln for ln in lines if not ln.startswith(("Age:", "Sex:"))]
    if not clinical:
        raise IngestError("no_clinical_text")
    return ConvertedDocument(text=_clean_lines("\n".join(lines)), metadata={
        "patient_ref": m.comp(m.field(pid, 3), 1).strip() or None,
        "encounter_ref": m.comp(m.field(pv1, 19), 1).strip() or None,
        "date_of_service": dos, "message_type": msg_type or None})


def _first_date(m: _HL7, where) -> Optional[str]:
    for seg, n in where:
        for f in m.seg(seg):
            d = _iso_date(m.comp(m.field(f, n), 1))
            if d:
                return d
    return None


def _hl7_orders(m: _HL7) -> List[str]:
    """One line per ORM RXO / RDE RXE order: drug, amount, units, route, frequency."""
    out = []
    orcs = m.seg("ORC")
    rxrs = m.seg("RXR")
    for i, rxo in enumerate(m.seg("RXO")):
        freq = _tq_freq(m, m.field(orcs[i], 7)) if i < len(orcs) else ""
        route = m.text(m.field(rxrs[i], 1)) if i < len(rxrs) else ""
        parts = [m.text(m.field(rxo, 1)), m.field(rxo, 2).strip(), m.comp(m.field(rxo, 4), 1).strip(),
                 route, freq, m.text(m.field(rxo, 7))]
        out.append(" ".join(p for p in parts if p))
    for i, rxe in enumerate(m.seg("RXE")):
        route = m.text(m.field(rxrs[i], 1)) if i < len(rxrs) else ""
        parts = [m.text(m.field(rxe, 2)), m.field(rxe, 3).strip(), m.comp(m.field(rxe, 5), 1).strip(),
                 route, _tq_freq(m, m.field(rxe, 1)), m.text(m.field(rxe, 7))]
        out.append(" ".join(p for p in parts if p))
    for tq1 in m.seg("TQ1"):                    # v2.5 timing: attach to the single order if unambiguous
        code = m.comp(m.field(tq1, 3), 1).strip()
        if code and len(out) == 1 and code not in out[0]:
            out[0] += f" {code}"
    return [o for o in out if o]


def _tq_freq(m: _HL7, tq: str) -> str:
    """TQ quantity/timing component 2 (interval), first sub-component = repeat pattern (e.g. BID)."""
    interval = m.comp(tq, 2)
    return interval.split(m.ss)[0].strip()


# ------------------------------------------------------------------ FHIR R4 JSON
class _Narrative(HTMLParser):
    """XHTML narrative -> text. Script/style content is dropped; block elements become line breaks."""
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def _narrative(div: str) -> str:
    p = _Narrative()
    p.feed(div or "")
    p.close()
    return _clean_lines(re.sub(r"[ \t]+", " ", "".join(p.out)))


def _ref(obj: Optional[dict]) -> Optional[str]:
    return (obj or {}).get("reference") if isinstance(obj, dict) else None


def _fhir(data: bytes) -> ConvertedDocument:
    try:
        res = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise IngestError("malformed_message") from None
    if not isinstance(res, dict):
        raise IngestError("malformed_message")
    rtype = res.get("resourceType")
    patient = None
    if rtype == "Bundle":
        resources = [e.get("resource") for e in res.get("entry") or [] if isinstance(e, dict)]
        resources = [r for r in resources if isinstance(r, dict)]
        docs = [r for r in resources if r.get("resourceType") == "DocumentReference"]
        comps = [r for r in resources if r.get("resourceType") == "Composition"]
        patients = [r for r in resources if r.get("resourceType") == "Patient"]
        if len(docs) + len(comps) > 1:
            raise IngestError("multiple_documents")
        if len(patients) > 1:
            raise IngestError("multiple_patients")
        patient = patients[0] if patients else None
        if docs:
            res, rtype = docs[0], "DocumentReference"
        elif comps:
            res, rtype = comps[0], "Composition"
        else:
            raise IngestError("no_clinical_text")
    if rtype == "DocumentReference":
        body = _docref_text(res)
        ctx = res.get("context") or {}
        dos = _iso_date((ctx.get("period") or {}).get("start")) or _iso_date(res.get("date"))
        enc = ctx.get("encounter")
        enc_ref = _ref(enc[0]) if isinstance(enc, list) and enc else _ref(enc)
        kind = "DocumentReference"
    elif rtype == "Composition":
        parts = []
        for sec in res.get("section") or []:
            txt = _narrative(((sec or {}).get("text") or {}).get("div", ""))
            if txt:
                parts.append(f"{sec.get('title')}:\n{txt}" if sec.get("title") else txt)
        body = "\n".join(parts)
        dos = _iso_date(res.get("date"))
        enc_ref = _ref(res.get("encounter"))
        kind = "Composition"
    else:
        raise IngestError("unsupported_fhir_resource")
    if not body.strip():
        raise IngestError("no_clinical_text")
    age = sex = None
    if patient:
        age = _age(patient.get("birthDate"), dos)
        sex = {"female": "Female", "male": "Male"}.get(str(patient.get("gender", "")).lower())
    text = _clean_lines("\n".join(_demographics(age, sex) + [body]))
    return ConvertedDocument(text=text, metadata={
        "patient_ref": _ref(res.get("subject")) or (f"Patient/{patient['id']}" if patient and patient.get("id") else None),
        "encounter_ref": enc_ref, "date_of_service": dos, "message_type": kind})


def _docref_text(res: dict) -> str:
    texts = []
    for c in res.get("content") or []:
        att = (c or {}).get("attachment") or {}
        ctype = str(att.get("contentType", "")).split(";")[0].strip().lower()
        if "data" not in att:
            if att.get("url"):
                raise IngestError("attachment_not_inline")
            continue
        if ctype not in ("text/plain", ""):
            raise IngestError("unsupported_attachment_type")
        try:
            texts.append(base64.b64decode(att["data"], validate=True).decode("utf-8"))
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise IngestError("malformed_message") from None
    if not texts:
        raise IngestError("no_clinical_text")
    return "\n".join(texts)


# ------------------------------------------------------------------ DOCX
def _docx(data: bytes) -> ConvertedDocument:
    if sniff_structured(data) != "docx":
        raise IngestError("unsupported_format")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED_BYTES:
            raise IngestError("too_large")
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = Document(io.BytesIO(data))
    lines = []
    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            lines.append(Paragraph(child, d).text)
        elif tag == "tbl":
            for row in Table(child, d).rows:
                cells = []
                for cell in row.cells:              # merged cells repeat; keep each once per row
                    t = cell.text.strip()
                    if t and (not cells or cells[-1] != t):
                        cells.append(t)
                if cells:
                    lines.append(" ".join(cells))
    text = _clean_lines("\n".join(lines))
    if not text:
        raise IngestError("no_clinical_text")
    return ConvertedDocument(text=text, metadata={"message_type": "docx"})
