"""
What produced a result, as a comparable fingerprint (user request 2026-11-26).

A stored result is reused for a duplicate submission only when it was produced by the same:
- pipeline version and rules version (settings);
- knowledge base: its label (class + name) and its revision (approved pharmacist rules, completed
  drugs, signed curated files);
- RxNorm release;
- build: a hash of the code and rule files that turn text into a result (src/nlp, src/coding,
  src/safety, src/pipeline, src/terminology, src/knowledge, src/schemas and data/knowledge,
  data/safety_rules, data/coding, data/guidelines). A behaviour fix changes the result even when
  nobody bumps a version number, so it must change the fingerprint too.
Terminology stores (ICD editions) are chosen per date of service and recorded in result.versions;
they are covered by the build hash only through their manifest (data/build/manifest.json).
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Dict, Optional

from src.config import settings

_CODE_DIRS = ("src/nlp", "src/coding", "src/safety", "src/pipeline", "src/terminology", "src/knowledge", "src/schemas")
_DATA_DIRS = ("data/knowledge", "data/safety_rules", "data/coding", "data/guidelines")
FINGERPRINT_KEYS = ("pipeline", "rules", "knowledge_base", "kb_revision", "build", "rxnorm")
_lock = threading.Lock()
_build: Optional[str] = None


def build_hash() -> str:
    """Hash of the code and rule files (computed once per process; a restart picks up edits)."""
    global _build
    with _lock:
        if _build is None:
            root = Path(settings.BASE_DIR)
            h = hashlib.sha256()
            files = []
            for d in _CODE_DIRS:
                files += sorted((root / d).rglob("*.py"))
            for d in _DATA_DIRS:
                files += sorted(p for p in (root / d).rglob("*") if p.is_file() and p.suffix in (".json", ".jsonl", ".yaml", ".csv"))
            manifest = Path(settings.BUILD_DIR) / "manifest.json"
            if manifest.exists():
                files.append(manifest)
            for p in files:
                h.update(p.relative_to(root).as_posix().encode() if p.is_relative_to(root) else p.name.encode())
                h.update(p.read_bytes())
            _build = h.hexdigest()[:16]
        return _build


def current_versions() -> Dict[str, str]:
    from src.knowledge import runtime
    from src.pipeline.orchestrator import knowledge_base_label
    from src.terminology.loader import get_rxnorm_catalog
    return {"pipeline": settings.PIPELINE_VERSION, "rules": settings.RULES_VERSION,
            "knowledge_base": knowledge_base_label(), "kb_revision": runtime.current().revision,
            "build": build_hash(), "rxnorm": get_rxnorm_catalog().version_label}


def fingerprint(versions: Dict[str, str]) -> str:
    payload = json.dumps({k: versions.get(k) for k in FINGERPRINT_KEYS}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def current_fingerprint() -> str:
    return fingerprint(current_versions())
