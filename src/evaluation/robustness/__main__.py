"""
    python -m src.evaluation.robustness generate --seed 4101 --n 2000 --out data/build/robustness_dev.jsonl
    python -m src.evaluation.robustness seal-heldout --reason "clinician-written set replaces engineer set"

generate writes GoldRecord JSONL (+ a .truth.jsonl beside it); the corpus is reproducible from the
seed and the code, so it is not committed. seal-heldout rewrites data/eval/robustness_heldout.lock.json
and needs an explicit reason: the held-out tables are never edited for tuning.
"""
import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

from src.evaluation.robustness import generator as G, phrases_heldout as H

ROOT = Path(__file__).resolve().parents[3]
LOCK = ROOT / "data" / "eval" / "robustness_heldout.lock.json"


def heldout_digest() -> str:
    src = (ROOT / "src" / "evaluation" / "robustness" / "phrases_heldout.py").read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(src + f"|seed={H.HELDOUT_SEED}".encode()).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.evaluation.robustness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--seed", type=int, default=4101)
    g.add_argument("--n", type=int, default=2000)
    g.add_argument("--profile", choices=("dev", "heldout"), default="dev")
    g.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("seal-heldout")
    s.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "generate":
        seed = H.HELDOUT_SEED if a.profile == "heldout" else a.seed
        specs = G.corpus_specs(a.n, seed=seed, profile=a.profile)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        with a.out.open("w", encoding="utf-8") as f, a.out.with_suffix(".truth.jsonl").open("w", encoding="utf-8") as ft:
            for sp in specs:
                rec, truth = G.generate(sp)
                f.write(json.dumps(rec.model_dump(mode="json", exclude={"base_dir"}), ensure_ascii=False) + "\n")
                ft.write(json.dumps(truth.to_json(), ensure_ascii=False) + "\n")
        print(f"{len(specs)} notes -> {a.out} (corpus {G.corpus_hash(specs)[:12]})")
    else:
        LOCK.write_text(json.dumps({"sha256": heldout_digest(), "seed": H.HELDOUT_SEED,
                                    "file": "src/evaluation/robustness/phrases_heldout.py",
                                    "sealed": date.today().isoformat(), "reason": a.reason}, indent=2) + "\n",
                        encoding="utf-8")
        print(f"sealed {LOCK.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
