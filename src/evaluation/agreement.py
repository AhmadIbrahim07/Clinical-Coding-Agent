"""
Inter-annotator agreement for double annotation (E2 target: Cohen's kappa >= 0.8).

Items from two annotators are aligned by span overlap; kappa is computed on the aligned items
for assertion, 3-character code and full code. Span agreement is reported as F1.
"""
from collections import Counter
from typing import Dict, Iterable, List, Sequence, Tuple

KAPPA_TARGET = 0.8


def cohen_kappa(a: Sequence, b: Sequence) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("need two equal-length, non-empty label sequences")
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if pe == 1.0:
        return 1.0 if po == 1.0 else 0.0
    return (po - pe) / (1 - pe)


def _spans(text: str, items: List[Dict]) -> List[Tuple[int, int, Dict]]:
    out = []
    for it in items:
        s = it.get("start")
        if s is None:
            s = text.find(it["text"])
            if s < 0:
                raise ValueError(f"span {it['text']!r} not in text")
        out.append((s, s + len(it["text"]), it))
    return out


def align(text: str, a_items: List[Dict], b_items: List[Dict]):
    """Greedy one-to-one alignment by character overlap. Returns (pairs, only_a, only_b)."""
    A, B = _spans(text, a_items), _spans(text, b_items)
    cands = sorted(((min(ae, be) - max(as_, bs), i, j) for i, (as_, ae, _) in enumerate(A)
                    for j, (bs, be, _) in enumerate(B) if min(ae, be) > max(as_, bs)), reverse=True)
    used_a, used_b, pairs = set(), set(), []
    for _, i, j in cands:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        pairs.append((A[i][2], B[j][2]))
    return pairs, [A[i][2] for i in range(len(A)) if i not in used_a], [B[j][2] for j in range(len(B)) if j not in used_b]


def _kappa_block(a: List, b: List) -> Dict:
    if not a:
        return {"n": 0, "kappa": None, "observed_agreement": None}
    return {"n": len(a), "kappa": round(cohen_kappa(a, b), 4),
            "observed_agreement": round(sum(x == y for x, y in zip(a, b)) / len(a), 4)}


def agreement_report(docs: Iterable[Tuple[str, Dict, Dict]]) -> Dict:
    """docs: (text, annotator_a, annotator_b) where each annotation has a `diagnoses` list."""
    tp = fa = fb = 0
    assertion_a, assertion_b, c3a, c3b, cfa, cfb = [], [], [], [], [], []
    for text, a, b in docs:
        pairs, only_a, only_b = align(text, a.get("diagnoses", []), b.get("diagnoses", []))
        tp += len(pairs)
        fa += len(only_a)
        fb += len(only_b)
        for x, y in pairs:
            assertion_a.append(x.get("assertion", "present"))
            assertion_b.append(y.get("assertion", "present"))
            ca, cb = (x.get("code") or "NONE").upper(), (y.get("code") or "NONE").upper()
            cfa.append(ca)
            cfb.append(cb)
            c3a.append(ca.replace(".", "")[:3])
            c3b.append(cb.replace(".", "")[:3])
    f1 = 2 * tp / (2 * tp + fa + fb) if tp + fa + fb else None
    rep = {"diagnosis_span_f1": f1, "aligned_items": tp,
           "assertion": _kappa_block(assertion_a, assertion_b),
           "code_3char": _kappa_block(c3a, c3b), "code_full": _kappa_block(cfa, cfb),
           "kappa_target": KAPPA_TARGET}
    ks = [rep[k]["kappa"] for k in ("assertion", "code_3char", "code_full") if rep[k]["kappa"] is not None]
    rep["meets_kappa_target"] = bool(ks) and all(k >= KAPPA_TARGET for k in ks)
    return rep
