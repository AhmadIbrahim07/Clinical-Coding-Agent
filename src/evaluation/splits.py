"""
Leakage-free splits and the locked test set (E2).

Records that share a patient OR a doctor are always in the same split (connected components of
the patient-doctor graph), so the test set never contains a patient or prescriber seen in training.
Assignment is deterministic: each component is placed by a hash of its smallest record id + seed.

The test split is locked by writing the SHA-256 of every test record to a lock file. Evaluating
the test split verifies the lock; any edited, added or removed test record is an error.
Re-locking an existing lock file is refused (delete it deliberately, with a documented reason).
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Sequence

DEFAULT_RATIOS = (("train", 0.70), ("dev", 0.15), ("test", 0.15))


class TestSetLockError(RuntimeError):
    __test__ = False  # not a pytest test class


def _components(records: Sequence) -> List[List]:
    parent: Dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for r in records:
        union(f"P:{r.patient_key}", f"D:{r.doctor_key}")
    groups: Dict[str, List] = {}
    for r in records:
        groups.setdefault(find(f"P:{r.patient_key}"), []).append(r)
    return list(groups.values())


def grouped_split(records: Sequence, seed: str = "e2", ratios=DEFAULT_RATIOS) -> Dict[str, str]:
    comps = _components(records)
    keyed = sorted(comps, key=lambda c: hashlib.sha256(f"{seed}:{min(r.record_id for r in c)}".encode()).hexdigest())
    total = len(records)
    bounds, acc = [], 0.0
    for name, ratio in ratios:
        acc += ratio
        bounds.append((name, acc * total))
    out: Dict[str, str] = {}
    placed = 0
    for comp in keyed:
        mid = placed + len(comp) / 2
        name = next((n for n, b in bounds if mid <= b), bounds[-1][0])
        for r in comp:
            out[r.record_id] = name
        placed += len(comp)
    return out


def _test_hashes(records: Sequence, assignment: Dict[str, str]) -> Dict[str, str]:
    return {r.record_id: r.content_hash() for r in records if assignment.get(r.record_id) == "test"}


def lock_test_set(records: Sequence, assignment: Dict[str, str], lock_path: Path) -> Dict:
    lock_path = Path(lock_path)
    if lock_path.exists():
        raise TestSetLockError(f"{lock_path} already exists; the test set is locked")
    hashes = _test_hashes(records, assignment)
    body = {"locked_at": datetime.now(timezone.utc).isoformat(), "n_test": len(hashes), "records": hashes,
            "assignment_sha256": hashlib.sha256(json.dumps(assignment, sort_keys=True).encode()).hexdigest()}
    body["lock_sha256"] = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps(body, indent=2), encoding="utf-8")
    return body


def verify_test_lock(records: Sequence, assignment: Dict[str, str], lock_path: Path) -> Dict:
    lock_path = Path(lock_path)
    if not lock_path.exists():
        raise TestSetLockError(f"no lock file at {lock_path}; lock the test set before evaluating it")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    now = _test_hashes(records, assignment)
    if now != lock["records"]:
        added = sorted(set(now) - set(lock["records"]))
        removed = sorted(set(lock["records"]) - set(now))
        changed = sorted(k for k in set(now) & set(lock["records"]) if now[k] != lock["records"][k])
        raise TestSetLockError(f"locked test set differs: added={added[:5]} removed={removed[:5]} changed={changed[:5]}")
    return lock
