"""
Pre-registered random sample of held-out v2 notes for the LLM-on run (docs/adr/0006-robustness-harness.md,
"Held-out v2: frozen result and the 300-note LLM sample").

    python scripts/heldout_v2_sample.py            # writes data/eval/heldout_v2_llm_sample.json (refuses to overwrite)
    python scripts/heldout_v2_sample.py --check    # re-derives the sample and compares it with the file

The free Groq tier allows about 80 LLM notes a day, so the full 1,500-note LLM run would need about 18 more
days. A simple random sample of 300 of the 1,500 notes is run instead. The seed and the ids are recorded
in ADR 0006 before the sample is run; the sample is never redrawn.

Selection: the 1,500 record ids in corpus order, `random.Random(seed).sample(ids, 300)`, stored in corpus
order. The ids follow from the note specs alone (no note text is generated or read), so the choice cannot
depend on any result.
"""
import argparse
import json
import platform
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SAMPLE_PATH = ROOT / "data" / "eval" / "heldout_v2_llm_sample.json"
SEED = 20261218            # chosen 2026-12-18 (the date), before the sample or any further v2 result was seen
SIZE = 300
N_V2 = 1500


def derive_ids(seed: int = SEED, size: int = SIZE):
    """(sample ids in corpus order, {id: area}, specs). Cheap: no note is generated."""
    from src.evaluation.robustness import generator as G, phrases_heldout_v2 as V
    specs = G.corpus_specs(N_V2, seed=V.HELDOUT_SEED, profile="heldout_v2")
    ids = [f"rb-{s.profile}-{s.area}-{s.seed:06d}" for s in specs]       # = generator.generate's record_id
    chosen = set(random.Random(seed).sample(ids, size))
    return [i for i in ids if i in chosen], {i: s.area for i, s in zip(ids, specs)}, specs


def derive(seed: int = SEED, size: int = SIZE) -> dict:
    from src.evaluation.robustness import generator as G, phrases_heldout_v2 as V
    picked, area, specs = derive_ids(seed, size)
    return {"profile": "heldout_v2", "corpus_hash": G.corpus_hash(specs), "corpus_n": N_V2,
            "corpus_seed": V.HELDOUT_SEED, "sample_seed": seed, "size": size,
            "method": "random.Random(sample_seed).sample(record ids in corpus order, size); stored in corpus order",
            "python": platform.python_version(),
            "per_area": dict(sorted(Counter(area[i] for i in picked).items())), "ids": picked}


def load(path: Path = SAMPLE_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="re-derive and compare with the stored sample")
    a = ap.parse_args(argv)
    s = derive()
    if a.check:
        stored = load()
        same = stored["ids"] == s["ids"] and stored["corpus_hash"] == s["corpus_hash"]
        print("sample matches" if same else "SAMPLE DIFFERS from the stored file")
        return 0 if same else 1
    if SAMPLE_PATH.exists():
        raise SystemExit(f"{SAMPLE_PATH} exists: the sample is pre-registered and is never redrawn")
    SAMPLE_PATH.write_text(json.dumps(s, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {SAMPLE_PATH.relative_to(ROOT)}: {len(s['ids'])} ids, seed {s['sample_seed']}, "
          f"corpus {s['corpus_hash'][:12]}; per area {s['per_area']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
