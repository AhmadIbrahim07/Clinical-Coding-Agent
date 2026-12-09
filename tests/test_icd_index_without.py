"""
Alphabetic Index "without" convention in the ICD store (src/terminology/icd_store.py), on a tiny
synthetic edition built in the test (runs in CI, no downloads):

- A word after "without" in an index entry marks an absent finding: it never counts as coverage
  ("Nausea (without vomiting)" does not cover the query word "vomiting").
- An entry that contradicts the query is skipped: "Vomiting without nausea" for "nausea and
  vomiting", or "Hernia, inguinal, with gangrene" for "... without gangrene".
- A query's own "without" words need no coverage from an entry that is neutral about them (the
  index default already means "not with X"); an entry that states the same "without" ranks first.
- Query side only: "w/o" is read as "without". "no X" / "denies X" are NOT handled here (negation
  belongs to the assertion module).
"""
import zipfile
from pathlib import Path

import pytest

from src.terminology import icd_store
from src.terminology.icd_store import StoreICDCatalog
from src.terminology.ingest import icd10cm
from tests.test_phase_b_icd import TABULAR, _order_line

INDEX = """<?xml version="1.0" encoding="utf-8"?>
<ICD10CM.index>
 <letter><title>H</title>
  <mainTerm><title>Hernia, hernial</title><code>K46.9</code>
   <term level="1"><title>inguinal<nemod>(direct) (indirect)</nemod></title><code>K40.90</code>
    <term level="2"><title>with gangrene</title><code>K40.40</code></term>
    <term level="2"><title>bilateral</title><code>K40.20</code>
     <term level="3"><title>recurrent</title><code>K40.21</code></term>
    </term>
   </term>
  </mainTerm>
 </letter>
 <letter><title>N</title>
  <mainTerm><title>Nausea<nemod>(without vomiting)</nemod></title><code>R11.0</code>
   <term level="1"><title>with vomiting</title><code>R11.2</code></term>
  </mainTerm>
 </letter>
 <letter><title>V</title>
  <mainTerm><title>Vomiting</title><code>R11.10</code>
   <term level="1"><title>with nausea</title><code>R11.2</code></term>
   <term level="1"><title>without nausea</title><code>R11.11</code></term>
  </mainTerm>
 </letter>
</ICD10CM.index>
"""

ROWS = [
    ("K40", 0, "Inguinal hernia"),
    ("K402", 0, "Bilateral inguinal hernia, without obstruction or gangrene"),
    ("K4020", 1, "Bilateral inguinal hernia, without obstruction or gangrene, not specified as recurrent"),
    ("K4021", 1, "Bilateral inguinal hernia, without obstruction or gangrene, recurrent"),
    ("K404", 0, "Unilateral inguinal hernia, with gangrene"),
    ("K4040", 1, "Unilateral inguinal hernia, with gangrene, not specified as recurrent"),
    ("K409", 0, "Unilateral inguinal hernia, without obstruction or gangrene"),
    ("K4090", 1, "Unilateral inguinal hernia, without obstruction or gangrene, not specified as recurrent"),
    ("K469", 1, "Unspecified abdominal hernia without obstruction or gangrene"),
    ("R11", 0, "Nausea and vomiting"),
    ("R110", 1, "Nausea"),
    ("R111", 0, "Vomiting"),
    ("R1110", 1, "Vomiting, unspecified"),
    ("R1111", 1, "Vomiting without nausea"),
    ("R112", 1, "Nausea with vomiting, unspecified"),
]


@pytest.fixture(scope="module")
def cat(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("icd_without")
    xml_zip, order_zip = tmp / "xml.zip", tmp / "order.zip"
    with zipfile.ZipFile(xml_zip, "w") as z:
        z.writestr("icd10cm-tabular-test.xml", TABULAR)
        z.writestr("icd10cm-index-test.xml", INDEX)
    with zipfile.ZipFile(order_zip, "w") as z:
        z.writestr("icd10cm-order-test.txt", "\n".join(_order_line(i + 1, *r) for i, r in enumerate(ROWS)))
    icd10cm.build(xml_zip, order_zip, tmp / "w.sqlite", "TEST-W", "2025-10-01", "2026-09-30")
    return StoreICDCatalog(tmp / "w.sqlite")


def _top(cat, q, k=5):
    return [c["code"] for c in cat.search_candidates(q, top_k=k)]


@pytest.mark.parametrize("query,code", [
    ("nausea and vomiting", "R11.2"),
    ("nausea with vomiting", "R11.2"),
    ("vomiting with nausea", "R11.2"),
    ("vomiting without nausea", "R11.11"),
    ("vomiting w/o nausea", "R11.11"),
    ("nausea without vomiting", "R11.0"),
    ("nausea w/o vomiting", "R11.0"),
    ("inguinal hernia without obstruction or gangrene", "K40.90"),
    ("inguinal hernia w/o obstruction or gangrene", "K40.90"),
    ("inguinal hernia with gangrene", "K40.40"),
])
def test_without_convention(cat, query, code):
    assert _top(cat, query)[0] == code, _top(cat, query)


@pytest.mark.parametrize("query,code", [("nausea", "R11.0"), ("vomiting", "R11.10"), ("inguinal hernia", "K40.90")])
def test_queries_without_without_are_unchanged(cat, query, code):
    assert _top(cat, query)[0] == code, _top(cat, query)


def test_contradicting_entry_is_never_an_exact_match(cat):
    ch = cat.search_channels("nausea and vomiting")
    assert ch["bm25"].get("R11.11", (0, ""))[1] != "exact_index"
    ch = cat.search_channels("inguinal hernia without obstruction or gangrene")
    assert ch["bm25"].get("K40.40", (0, ""))[1] != "exact_index"


def test_explicit_without_entry_beats_a_neutral_one(cat):
    ch = cat.search_channels("vomiting without nausea")["bm25"]
    assert ch["R11.11"][0] > ch["R11.10"][0]


@pytest.mark.parametrize("text,absent", [
    ("Vomiting without nausea", {"nausea"}),
    ("inguinal hernia without obstruction or gangrene", {"obstruction", "gangrene"}),
    ("(without vomiting)", {"vomiting"}),
    ("Nausea with vomiting", set()),
    ("hernia without obstruction, with gangrene", {"obstruction"}),
])
def test_without_tokens(text, absent):
    assert icd_store._without_tokens(text) == absent


@pytest.mark.parametrize("query", ["no nausea", "denies vomiting", "nausea, no vomiting"])
def test_no_and_denies_are_not_treated_as_without(query):
    assert icd_store._without_tokens(icd_store._query_text(query)) == set()


def test_w_slash_o_is_read_as_without_on_the_query_side():
    assert icd_store._query_text("Vomiting w/o nausea") == "Vomiting without nausea"
    assert icd_store._query_text("W/O nausea") == "without nausea"
