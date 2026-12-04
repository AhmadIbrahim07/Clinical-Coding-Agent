"""
Evaluation baseline and CI regression gate (see src/evaluation/baseline.py).

    python scripts/eval_baseline.py                                   # FY2027 store -> reports/baseline.json
    python scripts/eval_baseline.py --backend stub --out reports/baseline_stub.json
    python scripts/eval_baseline.py --backend stub --out reports/ci_eval.json --check reports/baseline_stub.json
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _backend(argv):
    for i, x in enumerate(argv):
        if x == "--backend" and i + 1 < len(argv):
            return argv[i + 1]
        if x.startswith("--backend="):
            return x.split("=", 1)[1]
    return None


if __name__ == "__main__":
    backend = _backend(sys.argv[1:])
    if backend and backend != "auto":
        # must be set before src.config is imported: catalogs are chosen at start-up
        os.environ["CLINICAL_AGENT_TERMINOLOGY_BACKEND"] = backend
    from src.evaluation.baseline import main
    sys.exit(main(sys.argv[1:]))
