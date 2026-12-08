"""
Confidence combination and calibration (C5).

combine(features) -> raw score from the available signals:
  retrieval          lexical/fuzzy match score of the candidate (always present)
  self_consistency   share of LLM selector samples agreeing (C2, when enabled)
  ocr_mean_confidence mean OCR confidence of the source document (when OCR was used)
A calibrator (isotonic via pool-adjacent-violators, or 2-parameter logistic/Platt) maps the raw
score to an empirical probability of being correct. It must be fitted on the locked gold set
(task E2):
    python -m src.coding.calibration fit gold.jsonl --method isotonic [--out data/build/calibration.json]
gold.jsonl lines: {"features": {...}, "correct": 0|1}. Until a calibrator file exists, outputs
carry confidence_calibrated = false and versions["calibration"] = "uncalibrated".
"""

import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence


def combine(features: Dict[str, float]) -> float:
    r = float(features.get("retrieval", 0.0))
    s = features.get("self_consistency")
    if s is not None:
        r = 0.5 * r + 0.5 * float(s)
    o = features.get("ocr_mean_confidence")
    if o is not None:
        r *= min(1.0, float(o) / 0.9)
    return max(0.0, min(1.0, r))


def ece(probs: Sequence[float], labels: Sequence[int], n_bins: int = 10) -> float:
    """Expected calibration error with equal-width bins."""
    if not probs:
        return 0.0
    total, err = len(probs), 0.0
    for b in range(n_bins):
        lo, hi = b / n_bins, (b + 1) / n_bins
        idx = [i for i, p in enumerate(probs) if (lo <= p < hi) or (b == n_bins - 1 and p == 1.0)]
        if idx:
            conf = sum(probs[i] for i in idx) / len(idx)
            acc = sum(labels[i] for i in idx) / len(idx)
            err += len(idx) / total * abs(acc - conf)
    return round(err, 6)


class IsotonicCalibrator:
    method = "isotonic"

    def __init__(self, xs: List[float], ys: List[float]):
        self.xs, self.ys = xs, ys  # block midpoints and fitted values (non-decreasing)

    @classmethod
    def fit(cls, x: Sequence[float], y: Sequence[int]) -> "IsotonicCalibrator":
        pts = sorted(zip(x, y))
        blocks = []  # [sum_y, count, min_x, max_x]
        for xi, yi in pts:
            blocks.append([float(yi), 1, xi, xi])
            while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
                s, n, lo, hi = blocks.pop()
                blocks[-1][0] += s
                blocks[-1][1] += n
                blocks[-1][3] = hi
        xs = [(b[2] + b[3]) / 2 for b in blocks]
        ys = [b[0] / b[1] for b in blocks]
        return cls(xs, ys)

    def predict(self, x: float) -> float:
        if not self.xs:
            return x
        if x <= self.xs[0]:
            return self.ys[0]
        if x >= self.xs[-1]:
            return self.ys[-1]
        for i in range(1, len(self.xs)):
            if x <= self.xs[i]:
                x0, x1, y0, y1 = self.xs[i - 1], self.xs[i], self.ys[i - 1], self.ys[i]
                return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        return self.ys[-1]

    def params(self):
        return {"xs": self.xs, "ys": self.ys}


class LogisticCalibrator:
    method = "logistic"

    def __init__(self, a: float, b: float):
        self.a, self.b = a, b

    @classmethod
    def fit(cls, x: Sequence[float], y: Sequence[int], iters: int = 3000, lr: float = 0.5) -> "LogisticCalibrator":
        a, b, n = 1.0, 0.0, len(x)
        for _ in range(iters):
            ga = gb = 0.0
            for xi, yi in zip(x, y):
                p = 1 / (1 + math.exp(-(a * xi + b)))
                ga += (p - yi) * xi
                gb += (p - yi)
            a -= lr * ga / n
            b -= lr * gb / n
        return cls(a, b)

    def predict(self, x: float) -> float:
        return 1 / (1 + math.exp(-(self.a * x + self.b)))

    def params(self):
        return {"a": self.a, "b": self.b}


def fit(x, y, method: str = "isotonic"):
    return (IsotonicCalibrator if method == "isotonic" else LogisticCalibrator).fit(x, y)


def save(cal, path: Path, report: Dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"method": cal.method, "params": cal.params(), "report": report,
                                "fitted_at": datetime.now(timezone.utc).isoformat()}, indent=2), encoding="utf-8")


def load(path: Path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    cal = IsotonicCalibrator(**d["params"]) if d["method"] == "isotonic" else LogisticCalibrator(**d["params"])
    cal.report = d.get("report", {})
    return cal


_CACHE: Dict[str, object] = {}


def active_calibrator() -> Optional[object]:
    from src.config import settings
    p = Path(settings.CALIBRATION_PATH)
    if not p.exists():
        return None
    key = f"{p}:{p.stat().st_mtime}"
    if key not in _CACHE:
        _CACHE.clear()
        _CACHE[key] = load(p)
    return _CACHE[key]


def calibration_label() -> str:
    cal = active_calibrator()
    if cal is None:
        return "uncalibrated"
    rep = getattr(cal, "report", {})
    return f"{cal.method} (n={rep.get('n')}, ECE={rep.get('ece_after')})"


REVIEW_ONLY = ("embedding", "llm_rewrite")
REVIEW_ONLY_MAX = 0.85


def apply(candidates, extra_features: Optional[Dict[str, float]] = None) -> None:
    cal = active_calibrator()
    for c in candidates:
        c.confidence_features.setdefault("retrieval", c.confidence)
        if extra_features:
            c.confidence_features.update(extra_features)
        raw = combine(c.confidence_features)
        if cal is not None:
            c.confidence = round(cal.predict(raw), 3)
            c.confidence_calibrated = True
        else:
            c.confidence = round(raw, 3)
            c.confidence_calibrated = False
        if getattr(c, "match_type", None) in REVIEW_ONLY or c.confidence_features.get("llm_corroborated"):
            # codes found only by embeddings or an LLM rewrite, or lifted by an LLM rewrite, stay
            # review-only (ADR 0002 / 0004)
            c.confidence = min(c.confidence, REVIEW_ONLY_MAX)


def main(argv: List[str]) -> Dict:
    ap = argparse.ArgumentParser(prog="python -m src.coding.calibration")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("gold")
    f.add_argument("--method", choices=["isotonic", "logistic"], default="isotonic")
    f.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    rows = [json.loads(l) for l in Path(args.gold).read_text(encoding="utf-8").splitlines() if l.strip()]
    x = [combine(r["features"]) for r in rows]
    y = [int(r["correct"]) for r in rows]
    cal = fit(x, y, args.method)
    report = {"n": len(rows), "ece_before": ece(x, y), "ece_after": ece([cal.predict(v) for v in x], y),
              "gold_sha256": hashlib.sha256(Path(args.gold).read_bytes()).hexdigest()}
    from src.config import settings
    save(cal, Path(args.out or settings.CALIBRATION_PATH), report)
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
