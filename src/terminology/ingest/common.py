"""Shared helpers for the ingest builders: hashing, manifest, SQLite setup."""

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def fresh_db(path: Path) -> sqlite3.Connection:
    """Create a new SQLite file at a temp path; caller renames it into place on success."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".building")
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(tmp)
    conn.execute("PRAGMA journal_mode=OFF")
    conn.execute("PRAGMA synchronous=OFF")
    return conn


def finalize_db(conn: sqlite3.Connection, path: Path):
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    tmp = path.with_suffix(path.suffix + ".building")
    os.replace(tmp, path)


def manifest_path(build_dir: Path) -> Path:
    return build_dir / "manifest.json"


def load_manifest(build_dir: Path) -> Dict[str, Any]:
    p = manifest_path(build_dir)
    if not p.exists():
        return {"icd": [], "rxnorm": None, "ddinter": None}
    return json.loads(p.read_text(encoding="utf-8"))


def save_manifest(build_dir: Path, manifest: Dict[str, Any]):
    build_dir.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path(build_dir).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, manifest_path(build_dir))


def upsert_icd_edition(manifest: Dict[str, Any], entry: Dict[str, Any]):
    editions: List[Dict[str, Any]] = [
        e for e in manifest.get("icd", [])
        if not (e["code_system"] == entry["code_system"] and e["edition"] == entry["edition"])
    ]
    editions.append(entry)
    editions.sort(key=lambda e: (e["code_system"], e["effective_from"]))
    manifest["icd"] = editions


def source_record(path: Path, url: Optional[str] = None) -> Dict[str, Any]:
    return {"file": path.name, "sha256": sha256_file(path), "bytes": path.stat().st_size, "url": url}
