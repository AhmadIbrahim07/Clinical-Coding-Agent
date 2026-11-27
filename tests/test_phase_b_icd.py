"""
B1 tests: ICD-10-CM / WHO ICD-10 code store, conventions from source data, edition selection.

Unit tests build a tiny synthetic edition from inline XML (no downloads needed).
Integration tests run against the real CDC stores when data/build/manifest.json exists.
"""
import io
import json
import zipfile
from pathlib import Path

import pytest

from src.config import settings
from src.terminology.icd_service import ICDService
from src.terminology.icd_store import StoreICDCatalog, ref_matches
from src.terminology.ingest import claml, icd10cm
from src.terminology.ingest.common import save_manifest, upsert_icd_edition

TABULAR = """<?xml version="1.0" encoding="utf-8"?>
<ICD10CM.tabular>
 <chapter><name>4</name><desc>Endocrine, nutritional and metabolic diseases (E00-E89)</desc>
  <section id="E08-E13"><desc>Diabetes mellitus (E08-E13)</desc>
   <diag><name>E10</name><desc>Type 1 diabetes mellitus</desc>
    <excludes1><note>type 2 diabetes mellitus (E11.-)</note></excludes1>
    <diag><name>E10.9</name><desc>Type 1 diabetes mellitus without complications</desc></diag>
   </diag>
   <diag><name>E11</name><desc>Type 2 diabetes mellitus</desc>
    <excludes1><note>type 1 diabetes mellitus (E10.-)</note></excludes1>
    <useAdditionalCode><note>code to identify control using insulin (Z79.4)</note></useAdditionalCode>
    <diag><name>E11.2</name><desc>Type 2 diabetes mellitus with kidney complications</desc>
     <diag><name>E11.22</name><desc>Type 2 diabetes mellitus with diabetic chronic kidney disease</desc>
      <useAdditionalCode><note>code to identify stage of chronic kidney disease (N18.1-N18.6)</note></useAdditionalCode>
     </diag>
    </diag>
    <diag><name>E11.9</name><desc>Type 2 diabetes mellitus without complications</desc></diag>
   </diag>
  </section>
 </chapter>
 <chapter><name>14</name><desc>Diseases of the genitourinary system (N00-N99)</desc>
  <section id="N17-N19"><desc>Acute kidney failure and chronic kidney disease (N17-N19)</desc>
   <diag><name>N18</name><desc>Chronic kidney disease (CKD)</desc>
    <codeFirst><note>any associated diabetic chronic kidney disease (E08.22, E09.22, E10.22, E11.22, E13.22)</note></codeFirst>
    <diag><name>N18.3</name><desc>Chronic kidney disease, stage 3 (moderate)</desc>
     <diag><name>N18.30</name><desc>Chronic kidney disease, stage 3 unspecified</desc></diag>
    </diag>
   </diag>
  </section>
 </chapter>
 <chapter><name>19</name><desc>Injury (S00-T88)</desc>
  <section id="S50-S59"><desc>Injuries to the elbow and forearm (S50-S59)</desc>
   <diag><name>S52</name><desc>Fracture of forearm</desc>
    <sevenChrDef><extension char="A">initial encounter for closed fracture</extension><extension char="D">subsequent encounter</extension></sevenChrDef>
    <diag><name>S52.521</name><desc>Torus fracture of lower end of right radius</desc></diag>
   </diag>
  </section>
 </chapter>
</ICD10CM.tabular>
"""

INDEX = """<?xml version="1.0" encoding="utf-8"?>
<ICD10CM.index>
 <letter><title>D</title>
  <mainTerm><title>Diabetes, diabetic<nemod>(mellitus) (sugar)</nemod></title><code>E11.9</code>
   <term level="1"><title>type 1</title><code>E10.9</code></term>
   <term level="1"><title>type 2</title><code>E11.9</code>
    <term level="2"><title>with chronic kidney disease</title><code>E11.22</code></term>
   </term>
  </mainTerm>
 </letter>
 <letter><title>F</title>
  <mainTerm><title>Fever<nemod>(of unknown origin)</nemod></title><code>R50.9</code>
   <term level="1"><title>Q</title><code>A78</code></term>
  </mainTerm>
 </letter>
</ICD10CM.index>
"""

ORDER_ROWS = [
    ("E10", 0, "Type 1 diabetes mellitus"), ("E109", 1, "Type 1 diabetes mellitus without complications"),
    ("E11", 0, "Type 2 diabetes mellitus"), ("E112", 0, "Type 2 diabetes mellitus with kidney complications"),
    ("E1122", 1, "Type 2 diabetes mellitus with diabetic chronic kidney disease"),
    ("E119", 1, "Type 2 diabetes mellitus without complications"),
    ("N18", 0, "Chronic kidney disease (CKD)"), ("N183", 0, "Chronic kidney disease, stage 3 (moderate)"),
    ("N1830", 1, "Chronic kidney disease, stage 3 unspecified"),
    ("S52", 0, "Fracture of forearm"), ("S52521", 0, "Torus fracture of lower end of right radius"),
    ("S52521A", 1, "Torus fracture of lower end of right radius, initial encounter for closed fracture"),
    ("S52521D", 1, "Torus fracture of lower end of right radius, subsequent encounter"),
]


def _order_line(i, code, billable, title):
    return f"{i:05d} {code:<7} {billable} {title[:60]:<60} {title}"


def _make_edition(tmp: Path, name: str, extra_rows=()) -> Path:
    xml_zip, order_zip = tmp / f"{name}-xml.zip", tmp / f"{name}-order.zip"
    with zipfile.ZipFile(xml_zip, "w") as z:
        z.writestr("icd10cm-tabular-test.xml", TABULAR)
        z.writestr("icd10cm-index-test.xml", INDEX)
    rows = list(ORDER_ROWS) + list(extra_rows)
    with zipfile.ZipFile(order_zip, "w") as z:
        z.writestr("icd10cm-order-test.txt", "\n".join(_order_line(i + 1, *r) for i, r in enumerate(rows)))
        z.writestr("icd10cm-order-addenda-test.txt",
                   "Add:         1 E1122   Type 2 diabetes mellitus w diabetic chronic kidney disease   "
                   "Type 2 diabetes mellitus with diabetic chronic kidney disease")
    return xml_zip, order_zip


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("icd")
    xml_zip, order_zip = _make_edition(tmp, "fy-a")
    meta = icd10cm.build(xml_zip, order_zip, tmp / "a.sqlite", "TEST-A", "2025-10-01", "2026-09-30")
    return tmp, meta, StoreICDCatalog(tmp / "a.sqlite", [{"code": "E11.9", "synonyms": ["t2dm"]},
                                                          {"code": "Z99.99", "synonyms": ["bogus"]}])


def test_order_file_billable_flags_and_seventh_character(mini):
    _, meta, cat = mini
    assert meta["counts"]["codes"] == len(ORDER_ROWS)
    assert cat.get_code("E11.9")["billable"] is True
    assert cat.get_code("E11")["billable"] is False
    s = cat.get_code("S52.521A")
    assert s["billable"] and s["seventh_character"] == "A"
    assert s["seventh_character_definitions"]["A"].startswith("initial encounter")
    assert "seventh_character_required" in cat.get_code("S52.521")["rule_flags"]
    assert s["laterality"] == "right"


def test_notes_inherited_from_category(mini):
    _, _, cat = mini
    e = cat.get_code("E11.22")
    assert any("E10" in t for t in e["excludes1"])  # inherited from E11
    assert "N18.1-N18.6" in e["use_additional_code"]


def test_excludes1_and_use_additional_from_source(mini):
    _, _, cat = mini
    flags = cat.validate_rules(["E11.22", "E10.9"])
    assert any(f.startswith("EXCLUDES1_VIOLATION: Code E11.22") for f in flags)
    assert any("USE_ADDITIONAL_CODE: E11.22" in f and "N18" in f for f in flags)
    assert not any("USE_ADDITIONAL_CODE: E11.22 - code to identify stage" in f
                   for f in cat.validate_rules(["E11.22", "N18.30"]))


def test_code_first_sequencing(mini):
    _, _, cat = mini
    assert any(f.startswith("CODE_FIRST_INSTRUCTION: Code N18.30") for f in cat.validate_rules(["N18.30", "E11.22"]))
    assert not any(f.startswith("CODE_FIRST_INSTRUCTION: Code N18.30") for f in cat.validate_rules(["E11.22", "N18.30"]))


def test_ref_ranges():
    assert ref_matches("N18.30", {"from": "N181", "to": "N186"})
    assert not ref_matches("N18.9", {"from": "N181", "to": "N186"})
    assert ref_matches("E10.9", {"from": "E10", "to": "E10"})


def test_index_defaults_and_nonessential_modifiers(mini):
    _, _, cat = mini
    # Index default "Diabetes (mellitus), type 2 -> E11.9" beats the non-billable E11 title
    top = cat.search_candidates("Type 2 diabetes mellitus", 3)
    assert top[0]["code"] == "E11.9" and top[0]["match_type"] == "exact_index"
    # Index codes that are not in the edition's order file are never returned (closed set)
    assert cat.search_candidates("Fever", 3) == []


def test_overlay_rejects_codes_not_in_edition(mini):
    _, _, cat = mini
    assert "Z99.99" in cat.overlay_rejected
    assert cat.search_candidates("t2dm", 1)[0]["code"] == "E11.9"


def test_addenda_loaded(mini):
    _, meta, _ = mini
    assert meta["counts"]["addenda_changes"] == 1


def test_edition_selection_by_date_and_jurisdiction(tmp_path):
    xa, oa = _make_edition(tmp_path, "a")
    xb, ob = _make_edition(tmp_path, "b", extra_rows=[("E11A", 1, "Type 2 diabetes mellitus without complications in remission")])
    manifest = {"icd": []}
    upsert_icd_edition(manifest, icd10cm.build(xa, oa, tmp_path / "a.sqlite", "FY-A", "2025-10-01", "2026-09-30"))
    upsert_icd_edition(manifest, icd10cm.build(xb, ob, tmp_path / "b.sqlite", "FY-B", "2026-10-01", "2027-09-30"))
    save_manifest(tmp_path, manifest)
    svc = ICDService(build_dir=tmp_path, backend="store")
    assert svc.select("2026-05-01", "US").catalog.edition == "FY-A"
    assert svc.select("2026-11-24", "US").catalog.edition == "FY-B"
    assert svc.select("2026-11-24", "US").catalog.has_code("E11.A")
    assert not svc.select("2026-05-01", "US").catalog.has_code("E11.A")
    none = svc.select("2024-01-01", "US")
    assert none.catalog is None and any(f.startswith("no_ICD-10-CM_edition") for f in none.flags)
    unknown_jur = svc.select("2026-11-24", "XX")
    assert unknown_jur.catalog is None and any("jurisdiction:XX" in f for f in unknown_jur.flags)
    assert "date_of_service_not_documented" in svc.select(None, "US").flags


def test_store_backend_required_but_missing(tmp_path):
    with pytest.raises(RuntimeError):
        ICDService(build_dir=tmp_path, backend="store")


CLAML = """<?xml version="1.0" encoding="UTF-8"?>
<ClaML version="2.0.0">
 <Class code="I" kind="chapter"><SubClass code="A00-A09"/><Rubric kind="preferred"><Label>Certain infectious and parasitic diseases</Label></Rubric></Class>
 <Class code="A00-A09" kind="block"><SuperClass code="I"/><SubClass code="A00"/><Rubric kind="preferred"><Label>Intestinal infectious diseases</Label></Rubric></Class>
 <Class code="A00" kind="category"><SuperClass code="A00-A09"/><SubClass code="A00.0"/><SubClass code="A00.9"/>
  <Rubric kind="preferred"><Label>Cholera</Label></Rubric></Class>
 <Class code="A00.0" kind="category"><SuperClass code="A00"/><Rubric kind="preferred"><Label>Cholera due to Vibrio cholerae 01, biovar cholerae</Label></Rubric>
  <Rubric kind="inclusion"><Label>Classical cholera</Label></Rubric></Class>
 <Class code="A00.9" kind="category"><SuperClass code="A00"/><Rubric kind="preferred"><Label>Cholera, unspecified</Label></Rubric>
  <Rubric kind="exclusion"><Label>carrier (Z22.1)</Label></Rubric></Class>
</ClaML>
"""


def test_who_icd10_claml_same_interface(tmp_path):
    p = tmp_path / "icd10.xml"
    p.write_text(CLAML, encoding="utf-8")
    meta = claml.build(p, tmp_path / "who.sqlite", "ICD-10", "2019", "2019-01-01", "9999-12-31")
    cat = StoreICDCatalog(tmp_path / "who.sqlite")
    assert meta["counts"]["codes"] == 3
    assert cat.code_system == "ICD-10"
    assert cat.get_code("A00.0")["billable"] and not cat.get_code("A00")["billable"]
    assert cat.get_code("A00.9")["excludes1"] == ["carrier (Z22.1)"]
    assert cat.search_candidates("Classical cholera", 1)[0]["code"] == "A00.0"


# ------------------------------------------------------------------ real CDC data (optional)
REAL = (settings.BUILD_DIR / "manifest.json").exists()
real = pytest.mark.skipif(not REAL, reason="real ICD stores not built (python -m src.terminology.ingest icd)")


@pytest.fixture(scope="module")
def svc():
    return ICDService(backend="store")


@real
def test_real_editions_loaded(svc):
    eds = {e["edition"] for e in svc.describe()["editions"]}
    assert {"FY2026", "FY2026-APR", "FY2027"} <= eds
    assert svc.describe()["overlay_rejected"] == {}


@real
def test_real_selection_and_new_fy2027_code(svc):
    fy27, fy26 = svc.select("2026-11-24").catalog, svc.select("2026-05-01").catalog
    assert fy27.edition == "FY2027" and fy26.edition == "FY2026-APR"
    assert fy27.has_code("C78.31") and not fy26.has_code("C78.31")  # added Oct 2026 (order addenda)


@real
@pytest.mark.parametrize("text,code", [
    ("Type 2 diabetes mellitus", "E11.9"), ("Essential hypertension", "I10"), ("Fever", "R50.9"),
    ("Pain", "R52"), ("Chest pain", "R07.9"), ("Tuberculosis", "A15.9"), ("Iron deficiency anemia", "D50.9"),
])
def test_real_top_candidate(svc, text, code):
    assert svc.current.search_candidates(text, 3)[0]["code"] == code


@real
def test_real_conventions_from_tabular(svc):
    e = svc.current.get_code("E11.22")
    assert e["billable"] and "N18.1-N18.6" in e["use_additional_code"]
    assert any("E10" in x for x in e["excludes1"])


def test_admin_terminology_reload_endpoint():
    from tests.helpers import auth_client
    c = auth_client(("admin",))
    status = c.get("/v1/admin/terminology").json()
    assert status["icd"]["editions"]
    reloaded = c.post("/v1/admin/terminology/reload")
    assert reloaded.status_code == 200
    assert reloaded.json()["icd"]["backend"] == status["icd"]["backend"]


def test_no_control_bytes_in_source_or_data():
    """Guards against shell-escaping accidents (e.g. '\b' written as a backspace byte)."""
    import re
    root = Path(__file__).resolve().parent.parent
    files = [p for d in ("src", "tests", "data/terminologies", "data/knowledge", "data/safety_rules", "frontend")
             for p in (root / d).rglob("*") if p.suffix in (".py", ".json", ".js", ".html", ".css")]
    bad = [str(p) for p in files if re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", p.read_bytes())]
    assert bad == []


def test_condition_abbreviation_expansion():
    from src.nlp.preprocessor import expand_condition_abbreviations as e
    assert e("COPD with HTN") == "Chronic obstructive pulmonary disease with Hypertension"
    assert e("CKD stage 3") == "Chronic kidney disease stage 3"
    assert e("Ma") == "Ma"  # case-sensitive: words are not mistaken for abbreviations


@real
@pytest.mark.parametrize("text,code", [("Atrial fibrillation", "I48.91"), ("Acute bronchitis", "J20.9"),
                                       ("Heart failure", "I50.9")])
def test_real_index_alternatives(svc, text, code):
    assert svc.current.search_candidates(text, 3)[0]["code"] == code


@real
def test_overlay_synonym_to_header_does_not_beat_index_default(svc):
    top = svc.current.search_candidates("diabetes", 3)[0]
    assert top["code"] == "E11.9" and top["billable"]
