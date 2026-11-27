"""
Phase I1-I3: drug knowledge importers (client decision 2026-11-26: free US sources, every rule
signed off by a named US-licensed pharmacist; first drug set = top 300 from AHRQ MEPS).

- MEPS ranking: fills are summed with the person weight (national estimate); combination products
  credit each ingredient; names map to RxNorm ingredients deterministically; unmapped names and
  suppressed rows are reported, never guessed.
- Label selection: only single-ingredient human prescription labels whose substance maps through
  RxNorm to the target ingredient; newest label per route.
- Extraction is deterministic and produces CANDIDATES with the label sentence as evidence. A value
  is proposed only when the label gives exactly one; otherwise the pharmacist chooses (abstain).
- MED-RT may_treat / ci_with become indication / contraindication candidates.
- ONC high-priority pairs expand to ingredient-pair candidates proposed as contraindicated.
"""
import io
import json
import zipfile

import pytest

from src.knowledge import extract, meps


class FakeCatalog:
    """name -> ingredients, like StoreRxNormCatalog.lookup_exact (PIN/salt names map to the IN)."""
    DB = {"atorvastatin": [("83367", "atorvastatin")], "atorvastatin calcium": [("83367", "atorvastatin")],
          "metformin": [("6809", "metformin")], "metformin hydrochloride": [("6809", "metformin")],
          "sitagliptin": [("593411", "sitagliptin")], "lisinopril": [("29046", "lisinopril")],
          "hydrochlorothiazide": [("5487", "hydrochlorothiazide")],
          "amphetamine": [("725", "amphetamine")], "dextroamphetamine": [("3288", "dextroamphetamine")],
          "fluticasone": [("41126", "fluticasone")], "simvastatin": [("36567", "simvastatin")],
          "clarithromycin": [("21212", "clarithromycin")], "sertraline": [("36437", "sertraline")],
          "phenelzine": [("8123", "phenelzine")], "omeprazole": [("7646", "omeprazole")],
          "esomeprazole": [("283742", "esomeprazole")], "atazanavir": [("343047", "atazanavir")]}

    def lookup_exact(self, name):
        ings = self.DB.get(" ".join(name.lower().split()))
        if not ings:
            return None
        return {"ingredient_rxcuis": [r for r, _ in ings], "generic_name": " / ".join(n.title() for _, n in ings)}


CAT = FakeCatalog()

# ------------------------------------------------------------------ MEPS


LAYOUT = """INPUT @1      DUID                              7.0
      @8      RXDRGNAM                         $30.0
      @38     PERWT23F                          10.2
"""


def _meps_zip(rows):
    lines = "".join(f"{i:07d}{name:<30}{w:>10.2f}\n" for i, (name, w) in enumerate(rows))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("h248a.dat", lines)
    return buf.getvalue()


def test_sas_layout_is_parsed():
    lay = meps.parse_sas_layout(LAYOUT)
    assert lay["RXDRGNAM"] == (7, 30) and lay["PERWT23F"] == (37, 10)


def test_ranking_weights_combinations_and_reports_unmapped(tmp_path):
    z = tmp_path / "h.zip"
    z.write_bytes(_meps_zip([("ATORVASTATIN", 1000.0), ("ATORVASTATIN", 500.0), ("METFORMIN", 1200.0),
                             ("LISINOPRIL-HYDROCHLOROTHIAZIDE", 300.0), ("FLUTICASONE NASAL", 200.0),
                             ("HORMONES/HORMONE MODIFIERS", 900.0), ("-15", 5000.0), ("MYSTERYDRUG", 50.0)]))
    out = meps.rank(z, LAYOUT, CAT, top_n=10)
    names = [e["name"] for e in out["entries"]]
    assert names[:2] == ["atorvastatin", "metformin"]
    atv = out["entries"][0]
    assert atv["rank"] == 1 and atv["rxcui"] == "83367" and atv["weighted_fills"] == 1500.0 and atv["records"] == 2
    lis = next(e for e in out["entries"] if e["name"] == "lisinopril")
    assert lis["weighted_fills"] == 300.0 and "LISINOPRIL-HYDROCHLOROTHIAZIDE" in lis["meps_names"]
    assert "hydrochlorothiazide" in names and "fluticasone" in names               # route word stripped
    unm = {u["name"] for u in out["unmapped"]}
    assert {"HORMONES/HORMONE MODIFIERS", "MYSTERYDRUG"} <= unm                       # reported, not guessed
    assert out["meta"]["suppressed_or_missing_records"] == 1                          # "-15"
    assert out["meta"]["weight_column"] == "PERWT23F"


def test_top_n_cuts_the_list(tmp_path):
    z = tmp_path / "h.zip"
    z.write_bytes(_meps_zip([("ATORVASTATIN", 3.0), ("METFORMIN", 2.0), ("SIMVASTATIN", 1.0)]))
    assert [e["name"] for e in meps.rank(z, LAYOUT, CAT, top_n=2)["entries"]] == ["atorvastatin", "metformin"]


# ------------------------------------------------------------------ label selection


def _label(subs, route="ORAL", eff="20250101", set_id="s1", **sections):
    return {"set_id": set_id, "version": "3", "effective_time": eff,
            "openfda": {"substance_name": subs, "route": [route], "product_type": ["HUMAN PRESCRIPTION DRUG"]},
            **{k: [v] for k, v in sections.items()}}


def test_label_selection_single_ingredient_newest_per_route():
    labels = [_label(["SITAGLIPTIN", "METFORMIN HYDROCHLORIDE"], set_id="combo", eff="20260901"),
              _label(["METFORMIN HYDROCHLORIDE"], set_id="old", eff="20200101"),
              _label(["METFORMIN HYDROCHLORIDE"], set_id="new", eff="20250601"),
              _label(["METFORMIN HYDROCHLORIDE"], route="INTRAVENOUS", set_id="iv", eff="20240101"),
              _label(["LISINOPRIL"], set_id="other")]
    sel = extract.select_labels(labels, "6809", CAT)
    assert {r: l["set_id"] for r, l in sel.items()} == {"oral": "new", "intravenous": "iv"}


# ------------------------------------------------------------------ extraction from labels

DRUG = {"rxcui": "6809", "name": "metformin"}


def test_single_max_dose_is_proposed_with_evidence():
    lab = _label(["METFORMIN HYDROCHLORIDE"], dosage_and_administration=(
        "2.1 Adult Dosage. The maximum recommended daily dose is 2,550 mg in adults. Take with meals."))
    c = [x for x in extract.from_label(DRUG, "oral", lab, names={}) if x["kind"] == "max_daily_dose"]
    assert len(c) == 1 and c[0]["proposed"] == {"max_daily_dose_mg": 2550.0, "route": "oral", "population": "adult"}
    ev = c[0]["evidence"][0]
    assert "2,550 mg" in ev["text"] and ev["section"] == "dosage_and_administration"
    assert ev["url"].endswith("setid=s1") and ev["version"] == "3 (2025-01-01)"


def test_conflicting_doses_abstain_and_list_options():
    lab = _label(["METFORMIN HYDROCHLORIDE"], dosage_and_administration=(
        "Immediate-release: the maximum recommended daily dose is 2550 mg. "
        "Extended-release: do not exceed 2000 mg per day."))
    c = next(x for x in extract.from_label(DRUG, "oral", lab, names={}) if x["kind"] == "max_daily_dose")
    assert c["proposed"] is None and sorted(o["max_daily_dose_mg"] for o in c["options"]) == [2000.0, 2550.0]


def test_mcg_and_gram_are_converted_and_no_number_means_no_candidate_value():
    lab = _label(["X"], dosage_and_administration="Maximum daily dose is 1.5 g. Maximum recommended daily dose is 300 mcg.")
    c = next(x for x in extract.from_label(DRUG, "oral", lab, names={}) if x["kind"] == "max_daily_dose")
    assert sorted(o["max_daily_dose_mg"] for o in c["options"]) == [0.3, 1500.0]
    lab2 = _label(["X"], dosage_and_administration="Titrate to effect.")
    c2 = next(x for x in extract.from_label(DRUG, "oral", lab2, names={}) if x["kind"] == "max_daily_dose")
    assert c2["proposed"] is None and c2["options"] == [] and c2["note"] == "no maximum daily dose found in label"


def test_renal_thresholds_by_action_and_measure():
    lab = _label(["METFORMIN HYDROCHLORIDE"], dosage_and_administration=(
        "Do not use in patients with eGFR below 30 mL/min/1.73 m2. Initiation is not recommended in patients with "
        "eGFR between 30 and 45 mL/min/1.73 m2."), contraindications="Severe renal impairment (eGFR below 30 mL/min/1.73 m 2).")
    rc = {x["subject"]: x for x in extract.from_label(DRUG, "oral", lab, names={}) if x["kind"] == "renal"}
    assert rc["renal:contraindicated"]["proposed"] == {"threshold": 30.0, "measure": "egfr", "apply_to_egfr": True}
    assert rc["renal:adjust"]["proposed"] == {"threshold": 45.0, "measure": "egfr", "apply_to_egfr": True}
    lab2 = _label(["X"], dosage_and_administration="Reduce the dose when creatinine clearance is less than 50 mL/min.")
    r2 = next(x for x in extract.from_label(DRUG, "oral", lab2, names={}) if x["kind"] == "renal")
    assert r2["proposed"] == {"threshold": 50.0, "measure": "crcl", "apply_to_egfr": False}


def test_ddi_mentions_in_contraindications_are_word_boundary_matched():
    names = {"clarithromycin": "21212", "sertraline": "36437", "metformin": "6809", "ra": "999"}
    lab = _label(["SIMVASTATIN"], contraindications=(
        "Concomitant use of strong CYP3A4 inhibitors (e.g. clarithromycin) is contraindicated. Contrast radiography."),
        drug_interactions="Avoid use with sertraline. Monitor glucose with metformin.")
    sim = {"rxcui": "36567", "name": "simvastatin"}
    ddi = {x["context"]["other_rxcui"]: x for x in extract.from_label(sim, "oral", lab, names=names) if x["kind"] == "ddi"}
    assert set(ddi) == {"21212", "36437"}                     # "ra" not in "radiography"; metformin sentence has no avoid
    assert ddi["21212"]["proposed"]["severity"] == "contraindicated"
    assert ddi["36437"]["proposed"] is None                   # from drug_interactions: pharmacist grades
    assert ddi["21212"]["subject"] == "ddi:21212|36567"       # symmetric key (sorted rxcuis)


def test_pregnancy_lactation_and_boxed_warning_are_evidence_only():
    lab = _label(["LISINOPRIL"], boxed_warning="WARNING: FETAL TOXICITY. Discontinue as soon as possible when pregnancy is detected.",
                 pregnancy="Use in the second and third trimesters reduces fetal renal function.",
                 lactation="Advise women not to breastfeed.")
    c = {x["kind"]: x for x in extract.from_label({"rxcui": "29046", "name": "lisinopril"}, "oral", lab, names={})}
    assert c["pregnancy"]["proposed"] is None and any("FETAL" in e["text"] for e in c["pregnancy"]["evidence"])
    assert c["lactation"]["proposed"] is None and "breastfeed" in c["lactation"]["evidence"][0]["text"]


# ------------------------------------------------------------------ MED-RT and ONC


def test_medrt_relations_become_candidates():
    rel = [{"rela": "may_treat", "className": "Diabetes Mellitus, Type 2", "classId": "D003924"},
           {"rela": "ci_with", "className": "Renal Insufficiency", "classId": "D051437"},
           {"rela": "ci_with", "className": "Drug Hypersensitivity", "classId": "D004342"}]
    c = extract.from_medrt(DRUG, rel, release="2026-11")
    ind = next(x for x in c if x["kind"] == "indication")
    assert ind["proposed"]["indication"] == "Diabetes Mellitus, Type 2"
    assert "Type 2 Diabetes Mellitus" in ind["proposed"]["terms"]                     # MeSH inversion undone
    ci = [x for x in c if x["kind"] == "contraindication"]
    assert [x["proposed"]["condition"] for x in ci] == ["Renal Insufficiency"]       # hypersensitivity -> allergy check
    assert ci[0]["proposed"]["severity"] == "contraindicated" and ci[0]["proposed"]["icd10cm_prefixes"] == []
    assert ci[0]["subject"] == "contraindication:medrt:D051437"


def test_onc_pairs_expand_to_resolvable_ingredients():
    data = json.loads((extract.ONC_PATH).read_text(encoding="utf-8"))
    c = extract.from_onc(data, CAT)
    pairs = {tuple(sorted((x["drug_name"], x["context"]["other_name"]))) for x in c}
    assert ("phenelzine", "sertraline") in pairs and ("clarithromycin", "simvastatin") in pairs
    assert ("atazanavir", "esomeprazole") in pairs                                   # printed "Esmoprazole" corrected
    x = next(x for x in c if {x["drug_name"], x["context"]["other_name"]} == {"sertraline", "phenelzine"})
    assert x["proposed"]["severity"] == "contraindicated" and "Phansalkar" in x["evidence"][0]["source"]
    assert all(x["kind"] == "ddi" for x in c)
    assert extract.from_onc_unresolved(data, CAT)                                    # unresolved members reported


# ------------------------------------------------------------------ fetch + build (network mocked)


def test_fetch_caches_and_build_produces_merged_candidates(tmp_path, monkeypatch):
    import httpx
    from src.config import settings
    from src.knowledge import __main__ as cli, sources
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sources, "PAUSE_SECONDS", 0)
    seen = []

    def fake(req):
        seen.append(req.url)
        if req.url.host == "api.fda.gov":
            assert "api_key" not in str(req.url) or settings.OPENFDA_API_KEY
            return httpx.Response(200, json={"results": [_label(["METFORMIN HYDROCHLORIDE"], dosage_and_administration=(
                "The maximum recommended daily dose is 2,550 mg."), contraindications="Severe renal impairment (eGFR below 30 mL/min/1.73 m2).")]})
        return httpx.Response(200, json={"rxclassDrugInfoList": {"rxclassDrugInfo": [
            {"minConcept": {"rxcui": "6809", "name": "metformin", "tty": "IN"}, "rela": "may_treat",
             "rxclassMinConceptItem": {"classId": "D003924", "className": "Diabetes Mellitus, Type 2", "classType": "DISEASE"}},
            {"minConcept": {"rxcui": "861007", "name": "metformin hydrochloride", "tty": "PIN"}, "rela": "may_treat",
             "rxclassMinConceptItem": {"classId": "D003924", "className": "Diabetes Mellitus, Type 2", "classType": "DISEASE"}}]}})
    monkeypatch.setattr(sources, "_transport", httpx.MockTransport(fake))
    drugs = [{"rxcui": "6809", "name": "metformin"}]
    counts = sources.fetch_all(drugs, progress=None)
    assert counts == {"drugs": 1, "labels": 1, "medrt_relations": 1, "no_label": 0}
    n = len(seen)
    sources.fetch_all(drugs, progress=None)
    assert len(seen) == n                                                    # served from cache
    rec = sources.load("openfda", "6809")
    assert rec["sha256"] and rec["fetched_at"] and "api_key" not in rec["params"]
    built = cli.build_candidates(drugs, CAT)
    kinds = {c["kind"] for c in built["candidates"] if c["drug_rxcui"] == "6809"}
    assert {"max_daily_dose", "renal", "indication"} <= kinds
    assert built["report"]["labels_used"] == 1 and built["report"]["no_cache"] == []


# ------------------------------------------------------------------ real-label phrasing (found on the 2026-11-26 import)


def _doses(text):
    lab = _label(["X"], dosage_and_administration=text)
    c = next(x for x in extract.from_label(DRUG, "oral", lab, names={}) if x["kind"] == "max_daily_dose")
    vals = [o["max_daily_dose_mg"] for o in c["options"]] or ([c["proposed"]["max_daily_dose_mg"]] if c["proposed"] else [])
    return sorted(vals), c


@pytest.mark.parametrize("text,expected", [
    ("Increase the dosage in increments of 500 mg weekly, up to a maximum of 2000 mg once daily with the evening meal.", [2000.0]),
    ("Adult recommended starting dose: 5 mg once daily with maximum dose 10 mg once daily.", [10.0]),
    ("The usual dose is 5 mg once daily, and the maximum dose is 10 mg once daily.", [10.0]),
    ("Titrate to the maximum total daily dosage of 2,550 mg.", [2550.0]),
])
def test_label_maximum_phrasings(text, expected):
    assert _doses(text)[0] == expected


@pytest.mark.parametrize("text", [
    "Adults and adolescents under 50 kg: a maximum total daily dose of 75 mg/kg (not to exceed 3,750 mg/day) is wrong to read as mg.",
    "Dosage should be adjusted up to a maximum of 0.61 mg per kg once daily.",
    "Starting dose is 300 mg three times daily; may be titrated up to 600 mg three times daily.",
    "Doses up to 80 mg have been used but do not appear to give greater effect.",
    "In patients taking clarithromycin, do not exceed atorvastatin calcium tablets 20 mg once daily.",
    "Pediatric patients 6 to 16 years: the maximum dose is 40 mg once daily.",
])
def test_weight_based_per_dose_conditional_and_paediatric_are_not_adult_daily_maximums(text):
    vals, _ = _doses(text)
    assert 75.0 not in vals and 0.61 not in vals and 600.0 not in vals and 80.0 not in vals and 20.0 not in vals
    assert 40.0 not in vals


def test_mixed_sentence_keeps_only_the_mg_value():
    vals, _ = _doses("Maximum total daily dose of 75 mg/kg, not to exceed 3,750 mg per day.")
    assert vals == [3750.0]


def test_evidence_is_centred_on_the_match():
    long = "Recommended dosage. " + "Titrate gradually based on response and tolerability; " * 30 + \
           "the maximum recommended daily dose is 2,550 mg in adults"
    _, c = _doses(long)
    assert "2,550 mg" in c["evidence"][0]["text"] and len(c["evidence"][0]["text"]) <= extract.SNIPPET + 10
