"""
    python -m src.evaluation.robustness generate --seed 4101 --n 2000 --out data/build/robustness_dev.jsonl
    python -m src.evaluation.robustness seal-heldout --reason "clinician-written set replaces engineer set"
    python -m src.evaluation.robustness seal-heldout --profile heldout_v2 --reason "..."

generate writes GoldRecord JSONL (+ a .truth.jsonl beside it); the corpus is reproducible from the
seed and the code, so it is not committed. seal-heldout rewrites data/eval/robustness_heldout.lock.json
(or robustness_heldout_v2.lock.json with --profile heldout_v2) and needs an explicit reason: the
held-out tables are never edited for tuning.
"""
import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

from src.evaluation.robustness import generator as G, phrases_heldout as H, phrases_heldout_v2 as H2

ROOT = Path(__file__).resolve().parents[3]
LOCK = ROOT / "data" / "eval" / "robustness_heldout.lock.json"
HELDOUT = {"heldout": (H, "phrases_heldout.py", LOCK),
           "heldout_v2": (H2, "phrases_heldout_v2.py", ROOT / "data" / "eval" / "robustness_heldout_v2.lock.json")}


def heldout_digest(profile: str = "heldout") -> str:
    mod, name, _ = HELDOUT[profile]
    src = (ROOT / "src" / "evaluation" / "robustness" / name).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(src + f"|seed={mod.HELDOUT_SEED}".encode()).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.evaluation.robustness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--seed", type=int, default=4101)
    g.add_argument("--n", type=int, default=2000)
    g.add_argument("--profile", choices=("dev", "heldout", "heldout_v2"), default="dev")
    g.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("seal-heldout")
    s.add_argument("--reason", required=True)
    s.add_argument("--profile", choices=tuple(HELDOUT), default="heldout")
    c = sub.add_parser("check-note", help="run one note (flags off) and print everything a reviewer needs")
    c.add_argument("file", type=Path)
    c.add_argument("--date", default=None, help="date of service (YYYY-MM-DD); default: from the note")
    a = ap.parse_args(argv)
    if a.cmd == "check-note":
        return check_note(a.file, a.date)
    if a.cmd == "generate":
        seed = HELDOUT[a.profile][0].HELDOUT_SEED if a.profile in HELDOUT else a.seed
        specs = G.corpus_specs(a.n, seed=seed, profile=a.profile)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        with a.out.open("w", encoding="utf-8") as f, a.out.with_suffix(".truth.jsonl").open("w", encoding="utf-8") as ft:
            for sp in specs:
                rec, truth = G.generate(sp)
                f.write(json.dumps(rec.model_dump(mode="json", exclude={"base_dir"}), ensure_ascii=False) + "\n")
                ft.write(json.dumps(truth.to_json(), ensure_ascii=False) + "\n")
        print(f"{len(specs)} notes -> {a.out} (corpus {G.corpus_hash(specs)[:12]})")
    else:
        mod, name, lock = HELDOUT[a.profile]
        lock.write_text(json.dumps({"sha256": heldout_digest(a.profile), "seed": mod.HELDOUT_SEED,
                                    "file": f"src/evaluation/robustness/{name}",
                                    "sealed": date.today().isoformat(), "reason": a.reason}, indent=2) + "\n",
                        encoding="utf-8")
        print(f"sealed {lock.relative_to(ROOT)}")
    return 0


def check_note(path: Path, date_of_service=None, out=None) -> int:
    """DoD-5: run a user's own note through the flags-off pipeline and print codes, alerts, flags,
    line accounting, invariant results and known-gap registry matches. Runs locally and prints to
    the terminal only; nothing is written or sent anywhere. Exit 0 = no unregistered violation."""
    from types import SimpleNamespace
    from src.config import settings
    from src.evaluation.robustness import invariants as I, known_gaps as KG
    for k in ("EXTERNAL_APIS_ENABLED", "ICD_EMBEDDINGS_ENABLED", "ICD_RERANKER_ENABLED", "VISION_LLM_ENABLED"):
        setattr(settings, k, False)
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator

    def w(line=""):
        (out or sys.stdout).write(line + "\n")

    text = path.read_text(encoding="utf-8")
    record = SimpleNamespace(record_id=path.name, text=text, date_of_service=date_of_service,
                             expected_alerts=[], diagnoses=[], medications=[], tags=[])
    truth = SimpleNamespace(injection_spans=[], not_active=[], contradiction_spans=[], missing_frequency=False)
    run = I.run_note(ClinicalPipelineOrchestrator(), record)
    res = run.result
    if res is None:
        w(f"CRASH (I1): {run.error}")
        return 1
    w(f"Status: {res.overall_status.value}   (ICD edition {res.versions.get('icd')}, {run.latency:.2f}s)")
    for r in res.routing_reasons:
        w(f"  reason: {r}")
    w()
    w("Diagnoses:")
    for d in res.diagnoses:
        top = d.codes[0] if d.codes else None
        code = f"{top.code} {top.title} [{top.status.value}, {top.confidence:.2f}]" if top else "no code"
        w(f"  - {d.documented_text!r}: {d.assertion.value} -> {code}")
    w()
    w("Medications:")
    for m in res.medications:
        flags = f"  flags: {', '.join(m.parse_flags)}" if m.parse_flags else ""
        w(f"  - {m.raw_text!r} -> {m.generic_name} {m.dose.value or ''}{m.dose.unit or ''} "
          f"{m.frequency or '(no frequency)'}{flags}")
    w()
    w(f"Allergies ({res.allergy_status}): {', '.join(res.allergies) or '-'}")
    w()
    w("Alerts:")
    for al in res.safety_alerts:
        w(f"  - {al.severity.value.upper()} {al.alert_type.value} {al.implicated_drugs}: {al.title} "
          f"({al.source_reference})")
    w()
    w(f"Review flags: {', '.join(res.review_flags) or '-'}")
    w()
    w("Line accounting (lines not used):")
    for la in res.line_accounting:
        if la.status != "used":
            w(f"  {la.status:8} {la.reason:30} {text[la.start:la.end][:70]!r}")
    used = sum(1 for la in res.line_accounting if la.status == "used")
    w(f"  ({used} of {len(res.line_accounting)} lines used)")
    vs = I.check(record, truth, run)
    lat = I.latency_violation([run.latency])
    vs += [lat] if lat else []
    gaps = KG.classify(vs, [], "")
    w()
    w("Invariants:")
    for i, desc in I.INVARIANTS.items():
        mine = [(v, g) for v, g in zip(vs, gaps) if v.id == i]
        if i in I.NEEDS_TRUTH:
            state = "n/a (needs generator truth)"
        elif not mine:
            state = "pass"
        else:
            state = "; ".join(f"{'KNOWN GAP ' + g if g else 'VIOLATION'}: {v.detail}" for v, g in mine)
        w(f"  {i:4} {state}   - {desc}")
    return 0 if all(gaps) else 2


if __name__ == "__main__":
    sys.exit(main())
