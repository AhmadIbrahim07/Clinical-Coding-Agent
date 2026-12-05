"""
Tune the embedding margin thresholds (ICD_EMBEDDING_MIN_Z / _FULL_Z) on the DEV set only.

    python scripts/tune_embeddings.py          # -> reports/embeddings_tuning.json

Never run this on data/eval/synthetic_v1.jsonl: that set measures the result. The dev set
(data/eval/synthetic_dev.jsonl, seed 2027) shares no record text with synthetic_v1, but it is
built from the same phrase tables (see docs/adr/0002), so keep the grid small.

Selection rule (decided before looking at results): the highest dev icd_top1_full; ties go to the
larger MIN_Z (more conservative); a setting is not eligible if dev misspelling or rare top-1 falls
below the flag-off run.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = "data/eval/synthetic_dev.jsonl"
GRID = [(2.0, 3.5), (2.5, 4.0), (3.0, 4.5), (3.5, 5.0), (4.0, 5.5)]
GUARD_TAGS = ("misspelling", "rare")


def _run(env_extra: dict, out: Path) -> dict:
    env = dict(os.environ, CLINICAL_AGENT_ENVIRONMENT="test", **env_extra)
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_baseline.py"), "--dataset", DEV, "--out", str(out)],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout[-2000:] + r.stderr[-2000:])
        raise SystemExit("eval_baseline failed")
    b = json.loads(out.read_text(encoding="utf-8"))
    m = b["report"]["metrics"]
    tag = lambda t: ((m["by_tag"].get(t) or {}).get("icd_top1_full") or {}).get("value")
    return {"icd_top1_full": b["headline"]["icd_top1_full"], "candidate_recall_at_10": b["headline"]["candidate_recall_at_10"],
            "icd_top1_3char": b["headline"]["icd_top1_3char"],
            "by_tag_top1": {t: tag(t) for t in ("paraphrase", "abbreviation", "misspelling", "rare")},
            "cutoff_drop": m["icd_error_attribution"]["buckets"]["cutoff_drop"],
            "retrieval_miss": m["icd_error_attribution"]["buckets"]["retrieval_miss"]}


def main():
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        off = _run({"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "false"}, Path(tmp) / "off.json")
        print("off", off, flush=True)
        for mn, full in GRID:
            r = _run({"CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED": "true", "CLINICAL_AGENT_ICD_EMBEDDING_MIN_Z": str(mn),
                      "CLINICAL_AGENT_ICD_EMBEDDING_FULL_Z": str(full)}, Path(tmp) / f"on_{mn}.json")
            r["eligible"] = all((r["by_tag_top1"][t] or 0) >= (off["by_tag_top1"][t] or 0) for t in GUARD_TAGS)
            results.append({"min_z": mn, "full_z": full, **r})
            print(mn, full, r, flush=True)
    eligible = [r for r in results if r["eligible"]]
    best = max(eligible, key=lambda r: (r["icd_top1_full"], r["min_z"])) if eligible else None
    out = {"dataset": DEV, "rule": "max dev icd_top1_full; ties -> larger MIN_Z; misspelling/rare top-1 >= flag off",
           "off": off, "grid": results, "chosen": best and {"min_z": best["min_z"], "full_z": best["full_z"]}}
    (ROOT / "reports" / "embeddings_tuning.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")
    print("chosen:", out["chosen"])


if __name__ == "__main__":
    main()
