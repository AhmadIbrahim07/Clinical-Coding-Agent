"""
Build terminology / knowledge stores from data/terminologies/sources.json.

    python -m src.terminology.ingest            # build everything whose raw files exist
    python -m src.terminology.ingest icd        # only ICD editions
    python -m src.terminology.ingest rxnorm ddinter
    python -m src.terminology.ingest icd-embeddings [--edition FY2027|all]   # not in the default set (slow)
    python -m src.terminology.ingest reranker-models [--model NAME]           # cross-encoder download (ADR 0003)
    python -m src.terminology.ingest ocg                                      # coding guidelines store + index (ADR 0005)

Stores are written atomically to data/build/ and recorded in data/build/manifest.json.
A running service picks them up via POST /v1/admin/terminology/reload (BR-044).
"""

import json
import sys
from pathlib import Path

from src.config import settings
from src.terminology.ingest.common import load_manifest, save_manifest, upsert_icd_edition


def _p(rel: str) -> Path:
    return settings.BASE_DIR / rel


def build_icd(sources, manifest, build_dir: Path):
    from src.terminology.ingest import icd10cm
    for src in sources.get("icd", []):
        xml_zip, order_zip = _p(src["xml_zip"]), _p(src["order_zip"])
        if not (xml_zip.exists() and order_zip.exists()):
            print(f"[skip] {src['code_system']} {src['edition']}: raw files missing")
            continue
        addenda = _p(src["addenda_zip"]) if src.get("addenda_zip") and _p(src["addenda_zip"]).exists() else None
        meta = icd10cm.build(xml_zip, order_zip, build_dir / src["db"], src["edition"],
                             src["effective_from"], src["effective_to"], src.get("jurisdiction", "US"),
                             addenda_zip=addenda)
        meta["url"] = src.get("url")
        upsert_icd_edition(manifest, meta)
        print(f"[ok] {meta['code_system']} {meta['edition']}: {json.dumps(meta['counts'])}")
    from src.terminology.ingest import claml
    for src in sources.get("icd_who", []):
        path = _p(src["claml"])
        if not path.exists():
            print(f"[skip] {src['code_system']} {src['edition']}: ClaML file missing")
            continue
        meta = claml.build(path, build_dir / src["db"], src["code_system"], src["edition"],
                           src["effective_from"], src["effective_to"], src.get("jurisdiction", "WHO"))
        upsert_icd_edition(manifest, meta)
        print(f"[ok] {meta['code_system']} {meta['edition']}: {json.dumps(meta['counts'])}")


def build_rxnorm(sources, manifest, build_dir: Path):
    from src.terminology.ingest import rxnorm
    src = sources.get("rxnorm")
    if not src or not _p(src["zip"]).exists():
        print("[skip] RxNorm: raw file missing")
        return
    meta = rxnorm.build(_p(src["zip"]), build_dir / src["db"], src["release"], src.get("subset"))
    meta["url"] = src.get("url")
    manifest["rxnorm"] = meta
    print(f"[ok] RxNorm {meta['release']}: {json.dumps(meta['counts'])}")


def build_ddinter(sources, manifest, build_dir: Path):
    from src.terminology.ingest import ddinter
    src = sources.get("ddinter")
    if not src or not _p(src["dir"]).exists():
        print("[skip] DDInter: raw files missing")
        return
    rx = manifest.get("rxnorm")
    if not rx:
        print("[skip] DDInter: build RxNorm first (interactions are keyed to RxNorm ingredients)")
        return
    meta = ddinter.build(_p(src["dir"]), build_dir / src["db"], build_dir / rx["db"],
                         settings.KNOWLEDGE_DIR / "drug_name_aliases.json", src)
    manifest["ddinter"] = meta
    print(f"[ok] DDInter: {json.dumps(meta['counts'])}")


def build_icd11(sources, manifest, build_dir: Path):
    from src.terminology.crosswalk import build_icd11_map
    src = sources.get("icd11_map")
    if not src or not _p(src["zip"]).exists():
        print("[skip] ICD-11 map: raw file missing")
        return
    meta = build_icd11_map(_p(src["zip"]), build_dir / src["db"], src["release"])
    meta["url"] = src.get("url")
    manifest["icd11_map"] = meta
    print(f"[ok] ICD-10->ICD-11 map {meta['release']}: {json.dumps(meta['counts'])}")


def build_icd_embeddings(manifest, build_dir: Path, edition_arg: str = None):
    """Embedding index per ICD-10-CM edition (docs/adr/0001). Default: settings.ICD_EMBEDDING_EDITIONS."""
    from src.terminology.ingest import icd_embeddings
    wanted = None if edition_arg == "all" else ([edition_arg] if edition_arg else list(settings.ICD_EMBEDDING_EDITIONS))
    for entry in manifest.get("icd", []):
        if entry.get("code_system") != "ICD-10-CM" or (wanted is not None and entry["edition"] not in wanted):
            continue
        if not (build_dir / entry["db"]).exists():
            print(f"[skip] embeddings {entry['edition']}: store missing")
            continue
        print(f"[..] embeddings {entry['edition']}: building (CPU; several minutes)", flush=True)
        entry["embeddings"] = icd_embeddings.build(entry, build_dir)
        save_manifest(build_dir, manifest)             # after each edition, so a later failure keeps it
        e = entry["embeddings"]
        print(f"[ok] embeddings {entry['edition']}: {e['count']} codes, dim {e['dim']}, {e['seconds']} s")


def build_ocg(sources, manifest, build_dir: Path):
    """ICD-10-CM Official Coding Guidelines -> section store + embedding index (ADR 0005)."""
    from src.knowledge import guidelines_ingest
    src = sources.get("ocg")
    if not src or not _p(src["pdf"]).exists():
        print("[skip] ocg: guideline PDF missing (see sources.json 'ocg')")
        return
    print(f"[..] ocg {src['edition']}: parsing {src['pdf']}", flush=True)
    manifest["ocg"] = guidelines_ingest.build(src, build_dir)
    e = manifest["ocg"]
    print(f"[ok] ocg {e['edition']}: {e['count']} sections, index {'yes' if e.get('embeddings') else 'no'}")


def fetch_reranker_models(model_arg: str = None):
    """Download the cross-encoder into ICD_EMBEDDING_CACHE_DIR (the only step that may download it)."""
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    name = model_arg or settings.ICD_RERANKER_MODEL
    print(f"[..] reranker {name}: downloading into {settings.ICD_EMBEDDING_CACHE_DIR}", flush=True)
    model = TextCrossEncoder(name, cache_dir=str(settings.ICD_EMBEDDING_CACHE_DIR))
    print(f"[ok] reranker {name}: test score {list(model.rerank('high blood pressure', ['hypertension']))}")


def main(argv):
    argv = list(argv)
    model_arg = None
    if "--model" in argv:
        i = argv.index("--model")
        model_arg = argv[i + 1]
        del argv[i:i + 2]
    edition_arg = None
    if "--edition" in argv:
        i = argv.index("--edition")
        edition_arg = argv[i + 1]
        del argv[i:i + 2]
    targets = set(argv) or {"icd", "rxnorm", "ddinter", "icd11"}
    sources = json.loads((settings.TERMINOLOGY_DIR / "sources.json").read_text(encoding="utf-8"))
    build_dir = settings.BUILD_DIR
    manifest = load_manifest(build_dir)
    if "icd" in targets:
        build_icd(sources, manifest, build_dir)
    if "rxnorm" in targets:
        build_rxnorm(sources, manifest, build_dir)
    if "ddinter" in targets:
        build_ddinter(sources, manifest, build_dir)
    if "icd11" in targets:
        build_icd11(sources, manifest, build_dir)
    if "icd-embeddings" in targets:
        build_icd_embeddings(manifest, build_dir, edition_arg)
    if "ocg" in targets:
        build_ocg(sources, manifest, build_dir)
    if "reranker-models" in targets:
        fetch_reranker_models(model_arg)
    save_manifest(build_dir, manifest)
    print(f"manifest: {build_dir / 'manifest.json'}")


if __name__ == "__main__":
    main(sys.argv[1:])
