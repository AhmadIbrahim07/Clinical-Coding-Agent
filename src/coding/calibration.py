"""
Confidence combination and calibration (C5).

combine(features) -> raw score from the available signals:
  retrieval          lexical/fuzzy match score of the candidate (always present)
  self_consistency   share of LLM selector samples agreeing (C2, when enabled)
  ocr_mean_confidence mean OCR confidence of the source document (when OCR was used)
A calibrator (isotonic via pool-adjacent-violators, or 2-parameter logistic/Platt) maps the raw
score to an empirical probability of being correct. It is fitted on non-test data only (never on
synthetic_v1, a held-out set or a locked test split):
    python -m src.coding.calibration fit rows.jsonl --method isotonic --backend store \
        --icd-edition "ICD-10-CM FY2027" --out <file>
rows.jsonl lines: {"features": {...}, "correct": 0|1}. The file records applies_to (backend, ICD
edition, and the SCOPED_FLAGS it was fitted with). No calibrator is configured by default
(CALIBRATION_PATH unset): a fit on the robustness dev corpus did not transfer to synthetic_v1, so
calibration waits for real labelled data (RB-45, docs/adr/0006-robustness-harness.md). Without a
calibrator, or outside its scope, outputs carry confidence_calibrated = false and
versions["calibration"] = "uncalibrated" (or "uncalibrated (config mismatch)" when only a pipeline
flag differs).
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
        self.xs, self.ys = xs, ys  # block end points and fitted values (both non-decreasing)

    @classmethod
    def fit(cls, x: Sequence[float], y: Sequence[int]) -> "IsotonicCalibrator":
        # rows with the same score are pooled first (RB-45): one fitted value per distinct score, never
        # split across blocks by label order
        pooled: Dict[float, List[float]] = {}
        for xi, yi in zip(x, y):
            s = pooled.setdefault(float(xi), [0.0, 0])
            s[0] += float(yi)
            s[1] += 1
        blocks = []  # [sum_y, count, min_x, max_x]
        for xi in sorted(pooled):
            blocks.append([pooled[xi][0], pooled[xi][1], xi, xi])
            # >= also merges equal means, so the stored step function has no redundant blocks
            while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] >= blocks[-1][0] / blocks[-1][1]:
                s, n, lo, hi = blocks.pop()
                blocks[-1][0] += s
                blocks[-1][1] += n
                blocks[-1][3] = hi
        # breakpoints at each block's lowest and highest score: constant inside a block, linear only
        # between blocks (RB-45; block midpoints made scores inside a wide block drift off its mean)
        xs, ys = [], []
        for s, n, lo, hi in blocks:
            for xb in ((lo,) if lo == hi else (lo, hi)):
                xs.append(xb)
                ys.append(s / n)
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


# Pipeline settings that change the raw-score distribution (RB-45). A calibrator is fitted for one
# combination and is applied only while the current settings match it.
SCOPED_FLAGS = ("LLM_QUERY_REWRITE", "LLM_CODE_SELECTOR", "ICD_EMBEDDINGS_ENABLED", "ICD_RERANKER_ENABLED")


def applies_to(backend: str, icd_edition: str, config: Optional[Dict[str, bool]] = None) -> Dict:
    """Scope of a calibrator: terminology backend, ICD edition label and pipeline flags (default:
    the current settings)."""
    from src.config import settings
    cfg = config if config is not None else {f: bool(getattr(settings, f)) for f in SCOPED_FLAGS}
    return {"backend": backend, "icd_edition": icd_edition, "config": cfg}


def save(cal, path: Path, report: Dict, applies_to: Optional[Dict] = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"method": cal.method, "params": cal.params(), "report": report,
            "fitted_at": datetime.now(timezone.utc).isoformat()}
    if applies_to is not None:
        body["applies_to"] = applies_to
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8", newline="\n")


def load(path: Path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    cal = IsotonicCalibrator(**d["params"]) if d["method"] == "isotonic" else LogisticCalibrator(**d["params"])
    cal.report = d.get("report", {})
    cal.applies_to = d.get("applies_to")
    return cal


def scope_status(cal, icd_edition: Optional[str] = None, backend: Optional[str] = None) -> str:
    """"ok" when the calibrator may be applied; "config_mismatch" when a pipeline flag differs from the
    one it was fitted with; "scope_mismatch" when the backend or ICD edition differs; "none" with no
    calibrator. A calibrator file without applies_to (older format) is applied everywhere."""
    if cal is None:
        return "none"
    scope = getattr(cal, "applies_to", None)
    if not scope:
        return "ok"
    from src.config import settings
    if any(bool(getattr(settings, f)) != bool(v) for f, v in (scope.get("config") or {}).items()):
        return "config_mismatch"
    if scope.get("backend") != backend or scope.get("icd_edition") != icd_edition:
        return "scope_mismatch"
    return "ok"


_CACHE: Dict[str, object] = {}


def active_calibrator() -> Optional[object]:
    from src.config import settings
    if not settings.CALIBRATION_PATH:
        return None                     # default: no calibrator, raw confidence (RB-45)
    p = Path(settings.CALIBRATION_PATH)
    if not p.exists():
        return None
    key = f"{p}:{p.stat().st_mtime}"
    if key not in _CACHE:
        _CACHE.clear()
        _CACHE[key] = load(p)
    return _CACHE[key]


def calibration_label(icd_edition: Optional[str] = None, backend: Optional[str] = None) -> str:
    cal = active_calibrator()
    status = scope_status(cal, icd_edition, backend)
    if status == "config_mismatch":
        return "uncalibrated (config mismatch)"
    if status != "ok":
        return "uncalibrated"
    rep = getattr(cal, "report", {})
    return f"{cal.method} (n={rep.get('n')}, ECE={rep.get('ece_after')})"


REVIEW_ONLY = ("embedding", "llm_rewrite")
REVIEW_ONLY_MAX = 0.85


def apply(candidates, extra_features: Optional[Dict[str, float]] = None,
          icd_edition: Optional[str] = None, backend: Optional[str] = None) -> None:
    cal = active_calibrator()
    if scope_status(cal, icd_edition, backend) != "ok":
        cal = None          # fitted for another backend / edition / pipeline config: output stays raw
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
    f.add_argument("--backend", default=None, help="scope: terminology backend the rows were produced with")
    f.add_argument("--icd-edition", default=None, help='scope: ICD edition label, e.g. "ICD-10-CM FY2027"')
    f.add_argument("--source", default=None, help="provenance of the rows (corpus, seed, hash)")
    args = ap.parse_args(argv)
    rows = [json.loads(l) for l in Path(args.gold).read_text(encoding="utf-8").splitlines() if l.strip()]
    x = [combine(r["features"]) for r in rows]
    y = [int(r["correct"]) for r in rows]
    cal = fit(x, y, args.method)
    report = {"n": len(rows), "ece_before": ece(x, y), "ece_after": ece([cal.predict(v) for v in x], y),
              "gold_sha256": hashlib.sha256(Path(args.gold).read_bytes().replace(b"\r\n", b"\n")).hexdigest()}
    if args.source:
        report["source"] = args.source
    scope = applies_to(args.backend, args.icd_edition) if args.backend and args.icd_edition else None
    from src.config import settings
    out = args.out or settings.CALIBRATION_PATH
    if not out:
        raise SystemExit("--out is required: no CALIBRATION_PATH is configured")
    save(cal, Path(out), report, applies_to=scope)
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
