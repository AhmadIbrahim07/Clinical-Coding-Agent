"""
Store-backed ICD catalog (B1). One instance per loaded edition (ICD-10-CM FYxxxx, WHO ICD-10, ...).

Same interface as the JSON stub ICDCatalog (get_code / search_candidates / validate_rules) so
the coding engine is unchanged. Coding conventions (Excludes1/2, Code first, Use additional
code, 7th characters) come from the official tabular data; notes at category, section and
chapter level are inherited by every code below them (ICD-10-CM Guidelines I.A.12).

A local overlay (abbreviations, curated SNOMED CT maps, curated specificity queries) is
applied on top; overlay entries whose code is not in the edition are rejected (closed set).
"""

import json
import re
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from rapidfuzz import fuzz, process

_STOP = {"of", "the", "and", "with", "without", "in", "on", "to", "a", "an", "for", "due", "nos", "or", "by", "at"}
_WORD = re.compile(r"[a-z0-9]+")


def _norm(s: str) -> str:
    return " ".join(_WORD.findall(s.lower()))


def _tokens(s: str) -> List[str]:
    return [t for t in _WORD.findall(s.lower()) if t not in _STOP and (len(t) > 1 or t.isdigit())]


_OR_ALT = re.compile(r"\bor\s+([A-Za-z0-9'-]+)", re.IGNORECASE)
_PLURAL_MARK = re.compile(r"\((?:s|es|ies)\)", re.IGNORECASE)


# "without X" marks X as ABSENT (index convention): the words after "without", up to the next
# "with", comma or parenthesis.
_WITHOUT = re.compile(r"\bwithout\s+([^,()]+?)(?=\s+with\b|[,()]|$)", re.IGNORECASE)


def _without_tokens(s: str) -> set:
    return {t for m in _WITHOUT.finditer(s or "") for t in _index_tokens(m.group(1))}


# Query side only: "w/o" is the clinical shorthand for "without". "no X" / "denies X" are NOT
# rewritten here: negation is decided by the assertion module, never by code search.
_W_SLASH_O = re.compile(r"\bw/o\b", re.IGNORECASE)


def _query_text(query: str) -> str:
    return _W_SLASH_O.sub("without", query or "")


def _index_tokens(s: str) -> set:
    """Index-entry tokens: plural markers like 'Pain(s)' removed; single letters KEPT
    ('Fever, Q' must not look like plain 'Fever')."""
    s = _PLURAL_MARK.sub("", s)
    return {t for t in _WORD.findall(s.lower()) if t not in _STOP}


def ref_matches(code: str, ref: Dict[str, str]) -> bool:
    """Does `code` fall inside a note reference {'from','to'} (dotless prefixes, inclusive)?"""
    c = code.replace(".", "").upper()
    lo, hi = ref["from"].upper(), ref["to"].upper()
    if lo == hi:
        return c.startswith(lo)
    return lo <= c[:len(lo)] and c[:len(hi)] <= hi


class StoreICDCatalog:
    def __init__(self, db_path: Path, overlay: Optional[List[Dict[str, Any]]] = None):
        self.db_path = Path(db_path)
        self._local = threading.local()
        meta = {k: json.loads(v) for k, v in self._conn().execute("SELECT key, value FROM meta")}
        self.meta = meta
        self.code_system: str = meta["code_system"]
        self.edition: str = meta["edition"]
        self.effective_from: str = meta["effective_from"]
        self.effective_to: str = meta["effective_to"]
        self.jurisdiction: str = meta.get("jurisdiction", "US")
        self.overlay: Dict[str, Dict[str, Any]] = {}
        self.overlay_rejected: List[str] = []
        self._synonyms: Dict[str, List[str]] = {}
        self._apply_overlay(overlay or [])
        # RB-55: search_channels() is a pure function of the query once the overlay is applied (the store is
        # read-only and the overlay is only set here), so repeated text - a long note of copied lines - is
        # searched once. Bounded LRU; callers get copies, so nothing they change reaches the cache.
        self._search_memo: "OrderedDict[str, Dict[str, Dict[str, Tuple[float, str]]]]" = OrderedDict()
        self._search_memo_lock = threading.Lock()

    # ---------------------------------------------------------------- plumbing
    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
            c.row_factory = sqlite3.Row
            self._local.conn = c
        return c

    @property
    def label(self) -> str:
        return f"{self.code_system} {self.edition}"

    def _apply_overlay(self, overlay: Iterable[Dict[str, Any]]):
        for e in overlay:
            code = e.get("code")
            if not code or not self._row(code):
                self.overlay_rejected.append(str(code))
                continue
            self.overlay[code] = e
            for syn in e.get("synonyms", []):
                self._synonyms.setdefault(_norm(syn), []).append(code)

    ROW_CACHE_SIZE = 50_000

    def _row(self, code: str) -> Optional[sqlite3.Row]:
        """One codes row (read-only store, so cached: RB-55, ranking looked the same codes up ~100 times a note)."""
        key = code.upper()
        cache = self.__dict__.setdefault("_row_cache", {})
        if key in cache:
            return cache[key]
        row = self._conn().execute("SELECT * FROM codes WHERE code = ?", (key,)).fetchone()
        if len(cache) >= self.ROW_CACHE_SIZE:
            cache.clear()
        cache[key] = row
        return row

    # Chapters excluded from free-text NER: external causes (20), factors influencing health
    # status / Z codes (21), special purpose U codes (22). Those are coded only from explicit lines.
    NER_EXCLUDED_CHAPTERS = ("20", "21", "22")

    def ner_phrases(self) -> List[str]:
        """Condition phrases for the sentence-level NER dictionary (C1), cached."""
        if getattr(self, "_ner_cache", None) is None:
            c = self._conn()
            excl = self.NER_EXCLUDED_CHAPTERS
            q = ",".join("?" * len(excl))
            phrases = [r[0] for r in c.execute(f"SELECT title FROM codes WHERE chapter IS NULL OR chapter NOT IN ({q})", excl)]
            phrases += [r[0] for r in c.execute(
                f"SELECT n.text FROM notes n JOIN codes k ON k.code = n.scope WHERE n.kind = 'inclusion' "
                f"AND (k.chapter IS NULL OR k.chapter NOT IN ({q}))", excl)]
            # Titles without the trailing ", unspecified" / " NOS" qualifier ("Chest pain, unspecified" -> "Chest pain")
            phrases += [re.sub(r",?\s+(unspecified|NOS)$", "", t, flags=re.I) for t in list(phrases)]
            if c.execute("SELECT count(*) FROM sqlite_master WHERE name='index_terms'").fetchone()[0]:
                rows = c.execute(
                    f"SELECT i.term FROM index_terms i JOIN codes k ON k.code = i.code "
                    f"WHERE (k.chapter IS NULL OR k.chapter NOT IN ({q})) AND "
                    f"(length(i.term) - length(replace(i.term, '>', ''))) <= 1", excl).fetchall()
                for (term,) in rows:
                    parts = [re.sub(r"\([^)]*\)", " ", p).split(",")[0].strip() for p in term.split(" > ")]
                    if len(parts) == 1:
                        phrases.append(parts[0])  # main term: "Fever"
                    elif parts[1] and not parts[1].lower().startswith(("with", "without", "due", "in ", "see")):
                        # one subterm level, natural word orders: "chest pain", "pain chest"
                        phrases += [f"{parts[1]} {parts[0]}", f"{parts[0]} {parts[1]}"]
            for e in self.overlay.values():
                phrases += e.get("synonyms", [])
            self._ner_cache = phrases
        return self._ner_cache

    def _fuzzy_index(self):
        """(normalized texts, codes) for the fuzzy channel: billable titles, index main terms /
        one-level subterms (both word orders), curated synonyms. Cached."""
        if getattr(self, "_fz", None) is None:
            c = self._conn()
            texts, codes = [], []
            for code, title in c.execute("SELECT code, title FROM codes WHERE billable = 1"):
                texts.append(_norm(re.sub(r",?\s+(unspecified|NOS)$", "", title, flags=re.I)))
                codes.append(code)
            if c.execute("SELECT count(*) FROM sqlite_master WHERE name='index_terms'").fetchone()[0]:
                for term, code in c.execute(
                        "SELECT term, code FROM index_terms WHERE complete = 1 AND "
                        "(length(term) - length(replace(term, '>', ''))) <= 1"):
                    parts = [re.sub(r"\([^)]*\)", " ", p).split(",")[0].strip() for p in term.split(" > ")]
                    for t in ([parts[0]] if len(parts) == 1 else [f"{parts[1]} {parts[0]}", f"{parts[0]} {parts[1]}"]):
                        texts.append(_norm(t))
                        codes.append(code)
            for syn, cs in self._synonyms.items():
                for code in cs:
                    texts.append(syn)
                    codes.append(code)
            self._fz = (texts, codes)
        return self._fz

    def has_code(self, code: str) -> bool:
        return self._row(code) is not None

    # ---------------------------------------------------------------- notes
    def _ancestors(self, code: str) -> List[str]:
        """Scopes whose notes apply to `code`: itself, tabular ancestors, section, chapter."""
        scopes, row, seen = [], self._row(code), set()
        section = chapter = None
        while row is not None and row["code"] not in seen:
            seen.add(row["code"])
            scopes.append(row["code"])
            section = section or row["section"]
            chapter = chapter or row["chapter"]
            nxt = row["parent"] or (row["tabular_code"] if row["tabular_code"] != row["code"] else None)
            row = self._row(nxt) if nxt else None
        if section:
            scopes.append(f"SEC:{section}")
        if chapter:
            scopes.append(f"CH:{chapter}")
        return scopes

    def notes(self, code: str, kind: str, inherited: bool = True) -> List[Dict[str, Any]]:
        scopes = self._ancestors(code) if inherited else [code.upper()]
        out = []
        for scope in scopes:
            for r in self._conn().execute("SELECT text, refs FROM notes WHERE scope = ? AND kind = ?", (scope, kind)):
                out.append({"scope": scope, "text": r["text"], "refs": json.loads(r["refs"])})
        return out

    # ---------------------------------------------------------------- public API
    def get_code(self, code: str) -> Optional[Dict[str, Any]]:
        row = self._row(code)
        if row is None:
            return None
        ov = self.overlay.get(row["code"], {})
        use_add = self.notes(row["code"], "use_additional")
        rule_flags = [] if row["billable"] else ["non_billable"]
        seven = json.loads(row["seventh_def"]) if row["seventh_def"] else None
        if seven and not row["seventh_char"]:
            rule_flags.append("seventh_character_required")
        chapter_title = None
        if row["chapter"]:
            ch = self._conn().execute("SELECT title FROM chapters WHERE id = ?", (row["chapter"],)).fetchone()
            chapter_title = ch["title"] if ch else None
        return {
            "code": row["code"],
            "title": row["title"],
            "short_title": row["short_title"],
            "code_system": self.code_system,
            "edition": self.edition,
            "chapter": chapter_title,
            "chapter_id": row["chapter"],
            "section": row["section"],
            "parent": row["parent"],
            "billable": bool(row["billable"]),
            "laterality": row["laterality"],
            "seventh_character_definitions": seven,
            "seventh_character": row["seventh_char"],
            "synonyms": ov.get("synonyms", []),
            "snomed_ct": ov.get("snomed_ct"),
            "inclusion_terms": [n["text"] for n in self.notes(row["code"], "inclusion", inherited=False)],
            "excludes1": [n["text"] for n in self.notes(row["code"], "excludes1")],
            "excludes2": [n["text"] for n in self.notes(row["code"], "excludes2")],
            "code_first": [n["text"] for n in self.notes(row["code"], "code_first")],
            "use_additional_code": "; ".join(n["text"] for n in use_add) or None,
            "code_also": [n["text"] for n in self.notes(row["code"], "code_also")],
            "rule_flags": rule_flags,
            "specificity_query": ov.get("specificity_query"),
        }

    def search_candidates(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        return self.merge_channels(self.search_channels(query), top_k=top_k)

    SEARCH_MEMO_SIZE = 4096

    def search_channels(self, query: str) -> Dict[str, Dict[str, Tuple[float, str]]]:
        """Per-channel best (score, match_type) per code: exact, bm25 (FTS5 + rescoring), fuzzy.
        Used as separate rankings by RRF fusion (src/coding/hybrid.py); merge_channels() gives the
        classic single list (search_candidates). Memoised per query (RB-55); each call returns a fresh copy."""
        with self._search_memo_lock:
            hit = self._search_memo.get(query)
            if hit is not None:
                self._search_memo.move_to_end(query)
        if hit is None:
            hit = self._search_channels_uncached(query)
            with self._search_memo_lock:
                self._search_memo[query] = hit
                while len(self._search_memo) > self.SEARCH_MEMO_SIZE:
                    self._search_memo.popitem(last=False)
        return {ch: dict(best) for ch, best in hit.items()}

    def _search_channels_uncached(self, query: str) -> Dict[str, Dict[str, Tuple[float, str]]]:
        channels: Dict[str, Dict[str, Tuple[float, str]]] = {"exact": {}, "bm25": {}, "fuzzy": {}}
        query = _query_text(query)
        qn = _norm(query)
        if not qn:
            return channels
        conn = self._conn()
        channel = "exact"

        def offer(code: str, score: float, match_type: str):
            best = channels[channel]
            if code not in best or score > best[code][0]:
                best[code] = (score, match_type)

        # 1. Exact matches: curated synonym, official title, inclusion term, index entry
        for code in self._synonyms.get(qn, []):
            row = self._row(code)
            # A curated synonym pointing at a non-billable header must not beat the official
            # index default (e.g. "diabetes" -> E11 header vs index default E11.9).
            offer(code, 0.99 if row and row["billable"] else 0.85, "exact_synonym")
        for r in conn.execute("SELECT code, billable FROM codes WHERE lower(title) = ?", (query.strip().lower(),)):
            offer(r["code"], 1.0 if r["billable"] else 0.85, "exact_title")
        for r in conn.execute("SELECT scope FROM notes WHERE kind='inclusion' AND lower(text) = ?", (query.strip().lower(),)):
            offer(r["scope"], 0.97, "exact_inclusion_term")

        # 2. FTS5 BM25 candidates, then rescoring against the matched text
        channel = "bm25"
        toks = _tokens(qn)
        rows: List[sqlite3.Row] = []
        if toks:
            sql = ("SELECT code, kind, ref, text FROM search_fts WHERE search_fts MATCH ? "
                   "ORDER BY bm25(search_fts) LIMIT 400")
            rows = conn.execute(sql, (" AND ".join(f'"{t}"' for t in toks),)).fetchall()
            if len(rows) < 10 and len(toks) > 1:
                rows += conn.execute(sql, (" OR ".join(f'"{t}"' for t in toks),)).fetchall()
        qtok = set(toks)
        q_absent = _without_tokens(qn)
        present = [t for t in toks if t not in q_absent]
        if q_absent and present:
            # also fetch entries neutral about the absent words ("Hernia, inguinal" for "inguinal
            # hernia without obstruction or gangrene"); they are rescored below like any row
            rows += conn.execute(sql, (" AND ".join(f'"{t}"' for t in dict.fromkeys(present)),)).fetchall()
        kind_w = {"title": 1.0, "inclusion": 0.97}
        for r in rows:
            code = r["code"]
            if r["kind"] == "index":
                # Alphabetic Index: essential words must match; nonessential modifiers and
                # main-term variants are optional (ICD-10-CM Guidelines I.A.11 / index conventions).
                ix = conn.execute("SELECT essential, optional, complete FROM index_terms WHERE id = ?",
                                  (r["ref"],)).fetchone()
                # "atrial or auricular": the word after "or" is an alternative, not required
                alternatives = _OR_ALT.findall(ix["essential"])
                ess = _index_tokens(_OR_ALT.sub(" ", ix["essential"]))
                opt = _index_tokens(ix["optional"]) | _index_tokens(" ".join(alternatives))
                # "without X" marks an absent finding (index convention):
                #  - it never covers a query word ("Nausea (without vomiting)" vs "... vomiting");
                #  - an entry contradicting the query is skipped ("Vomiting without nausea" for
                #    "nausea and vomiting"; "with gangrene" for "without ... gangrene");
                #  - the query's own absent words need no coverage from a neutral entry (the index
                #    default already means "not with X"), but an entry stating the same "without"
                #    ranks above a neutral one (0.98 vs 0.96).
                # A query without "without" (q_absent empty) scores exactly as before.
                e_absent = _without_tokens(ix["essential"])
                o_absent = _without_tokens(ix["optional"])
                opt -= o_absent
                if (e_absent & (qtok - q_absent)) or ((ess - e_absent) & q_absent):
                    continue
                if not ess or not qtok:
                    continue
                needed = (qtok - q_absent) or qtok
                precision = len(qtok & ess) / len(ess)
                coverage = len(needed & (ess | opt)) / len(needed)
                if precision == 1.0 and coverage == 1.0:
                    explicit = q_absent <= (e_absent | o_absent)
                    score, mt = (0.98 if explicit else 0.96), "exact_index"
                else:
                    score, mt = 0.5 * precision + 0.5 * coverage, "fts_index"
                if not ix["complete"]:
                    score *= 0.9  # index points to an incomplete code ("-"): more characters needed
            else:
                text = _norm(r["text"])
                ttok = set(_tokens(text))
                coverage = len(qtok & ttok) / len(qtok) if qtok else 0.0
                if coverage == 0:
                    continue
                ts = fuzz.token_set_ratio(qn, text) / 100.0
                tsort = fuzz.token_sort_ratio(qn, text) / 100.0
                score = (0.45 * ts + 0.35 * coverage + 0.20 * tsort) * kind_w.get(r["kind"], 0.95) * 0.95
                mt = f"fts_{r['kind']}"
            row = self._row(code)
            if row is None:
                continue
            if not row["billable"]:
                score *= 0.93
            offer(code, round(score, 3), mt)

        # 3. Character-level fuzzy channel (misspellings), only when nothing strong was found
        channel = "fuzzy"
        found = [v[0] for ch in ("exact", "bm25") for v in channels[ch].values()]
        if not found or max(found) < 0.9:
            texts, codes = self._fuzzy_index()
            for _, s, idx in process.extract(qn, texts, scorer=fuzz.token_sort_ratio, limit=15, score_cutoff=80):
                row = self._row(codes[idx])
                if row is None:
                    continue
                score = s / 100.0 * 0.92 * (1.0 if row["billable"] else 0.93)
                offer(codes[idx], round(score, 3), "fuzzy_char")

        return channels

    def _ranked(self, best: Dict[str, Tuple[float, str]]) -> List[Tuple[float, bool, int, str, str, str]]:
        ranked = []
        for code, (score, mt) in best.items():
            row = self._row(code)
            if row is None:
                continue
            ranked.append((score, bool(row["billable"]), -len(row["title"]), code, row["title"], mt))
        ranked.sort(reverse=True)
        return ranked

    def rank_channel(self, best: Dict[str, Tuple[float, str]], top_k: int = 20) -> List[str]:
        """Codes of one channel, best first (same ordering rule as search_candidates)."""
        return [c for _, _, _, c, _, _ in self._ranked(best)[:top_k]]

    def merge_channels(self, channels: Dict[str, Dict[str, Tuple[float, str]]], top_k: int = 5) -> List[Dict[str, Any]]:
        """Best (score, match_type) per code across channels, in channel order exact -> bm25 -> fuzzy
        (an equal later score never replaces an earlier one), ranked as before."""
        best: Dict[str, Tuple[float, str]] = {}
        for ch in ("exact", "bm25", "fuzzy"):
            for code, (score, mt) in channels.get(ch, {}).items():
                if code not in best or score > best[code][0]:
                    best[code] = (score, mt)
        return [{"code": c, "title": t, "score": s, "match_type": mt, "billable": b,
                 "code_system": self.code_system, "edition": self.edition}
                for s, b, _, c, t, mt in self._ranked(best)[:top_k]]


    def validate_rules(self, selected_codes: List[str]) -> List[str]:
        """
        Coding conventions among the selected codes, from official tabular notes:
        Excludes1 conflicts, Use additional code, Code first (sequencing), non-billable codes.
        """
        flags: List[str] = []
        codes = [c for c in selected_codes if c]
        for i, code in enumerate(codes):
            entry = self._row(code)
            if entry is None:
                flags.append(f"CODE_NOT_IN_EDITION: {code} is not a valid {self.label} code")
                continue
            others = [c for c in codes if c != code]
            for note in self.notes(code, "excludes1"):
                for other in others:
                    if any(ref_matches(other, ref) for ref in note["refs"]):
                        flags.append(f"EXCLUDES1_VIOLATION: Code {code} ({entry['title']}) excludes {other} ({note['text']})")
            for note in self.notes(code, "use_additional"):
                if note["refs"] and not any(ref_matches(o, ref) for o in others for ref in note["refs"]):
                    # Notes pointing only at Z codes / external causes (tobacco exposure, long-term
                    # drug use) are 'if applicable' context codes: advisory, not a coding error.
                    # Section/chapter-level notes (e.g. the circulatory chapter's tobacco note) are
                    # likewise context codes, unlike a code's own note (E11.22 -> CKD stage).
                    advisory = (all(r["from"][:1] in "VWXYZ" for r in note["refs"])
                                or note["scope"].startswith(("CH:", "SEC:")))
                    prefix = "ADVISORY_USE_ADDITIONAL_CODE" if advisory else "USE_ADDITIONAL_CODE"
                    flags.append(f"{prefix}: {code} - {note['text']}")
            for note in self.notes(code, "code_first"):
                if not note["refs"]:
                    continue
                before = codes[:i]
                if not any(ref_matches(o, ref) for o in before for ref in note["refs"]):
                    flags.append(f"CODE_FIRST_INSTRUCTION: Code {code} - code first {note['text']}")
            if not entry["billable"]:
                flags.append(f"NON_BILLABLE_CODE: {code} ({entry['title']}) is a category/header; more specificity is required")
        return flags
