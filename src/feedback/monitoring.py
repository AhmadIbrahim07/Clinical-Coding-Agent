"""
Monitoring statistics (E3): distribution drift (PSI, KL) and spike detection for weekly series.

spike(): the current (last) week is compared with the earlier weeks. An alert needs BOTH a jump of
more than 3 standard deviations AND an absolute change of at least `min_delta` (default 5
percentage points), so that a perfectly flat history does not alert on noise.
"""
import math
from typing import Dict, List, Optional, Sequence

EPS = 1e-4


def _norm(d: Dict[str, float]) -> Dict[str, float]:
    t = sum(d.values()) or 1
    return {k: v / t for k, v in d.items()}


def psi(expected: Dict[str, float], actual: Dict[str, float]) -> float:
    e, a = _norm(expected), _norm(actual)
    out = 0.0
    for k in set(e) | set(a):
        pe, pa = max(e.get(k, 0), EPS), max(a.get(k, 0), EPS)
        out += (pa - pe) * math.log(pa / pe)
    return round(out, 4)


def kl(p: Dict[str, float], q: Dict[str, float]) -> float:
    """KL(P || Q) in nats; P = recent, Q = baseline. Zero bins are smoothed with EPS."""
    pn, qn = _norm(p), _norm(q)
    out = 0.0
    for k in set(pn) | set(qn):
        pk, qk = max(pn.get(k, 0), EPS), max(qn.get(k, 0), EPS)
        out += pk * math.log(pk / qk)
    return round(out, 4)


def spike(series: Sequence[float], direction: str = "up", min_delta: float = 0.05, min_history: int = 3) -> Optional[Dict]:
    vals = [v for v in series if v is not None]
    if len(vals) < min_history + 1:
        return None
    hist, cur = vals[:-1], vals[-1]
    mean = sum(hist) / len(hist)
    sd = (sum((h - mean) ** 2 for h in hist) / len(hist)) ** 0.5
    delta = cur - mean if direction == "up" else mean - cur
    return {"current": round(cur, 4), "baseline_mean": round(mean, 4), "baseline_sd": round(sd, 4),
            "direction": direction, "alert": delta > 3 * sd and delta >= min_delta}


def weekly_alerts(d: Dict) -> List[str]:
    out = []
    for key, name in (("hold_rate_spike", "hold_rate_spike"), ("override_rate_spike", "override_rate_spike"),
                      ("ocr_confidence_drift", "ocr_confidence_drop")):
        if (d.get(key) or {}).get("alert"):
            out.append(name)
    drift = d.get("routing_drift") or {}
    if (drift.get("routing_psi") or 0) > 0.25:
        out.append("routing_drift_significant")
    return out
