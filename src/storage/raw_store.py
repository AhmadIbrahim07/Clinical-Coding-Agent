"""
Write-once, content-addressed raw document store (D1, FR-105; WORM-style).

- Path = RAW_STORE_DIR/<sha[0:2]>/<sha>.bin. The same bytes always map to the same object.
- Objects are never overwritten: an existing object is verified (SHA-256 recomputed) and reused.
- Files are made read-only after writing; reads re-verify the checksum (tamper detection).
This emulates object-lock locally; in production map it to S3/MinIO with Object Lock
(compliance mode) and the same key scheme.
"""

import hashlib
import os
import stat
from pathlib import Path
from typing import Tuple

from src.config import settings


class RawStoreIntegrityError(RuntimeError):
    pass


class RawStore:
    def __init__(self, root: Path = None):
        self.root = Path(root or settings.RAW_STORE_DIR)

    def _path(self, sha: str) -> Path:
        return self.root / sha[:2] / f"{sha}.bin"

    def put(self, data: bytes) -> Tuple[str, Path, bool]:
        """Returns (sha256, path, created). Never overwrites."""
        sha = hashlib.sha256(data).hexdigest()
        p = self._path(sha)
        if p.exists():
            self.verify(sha)
            return sha, p, False
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, p)  # atomic create-if-absent; fails if another writer won
        except FileExistsError:
            pass
        except OSError:
            if not p.exists():
                os.replace(tmp, p)
        if tmp.exists():
            os.unlink(tmp)
        os.chmod(p, stat.S_IREAD | stat.S_IRGRP)
        return sha, p, True

    def get(self, sha: str) -> bytes:
        data = self._path(sha).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise RawStoreIntegrityError(f"raw object {sha[:12]}... failed checksum verification")
        return data

    def verify(self, sha: str) -> bool:
        self.get(sha)
        return True

    def delete(self, sha: str) -> bool:
        """Retention expiry only (src/storage/retention.py): the one sanctioned removal from the WORM store."""
        p = self._path(sha)
        if not p.exists():
            return False
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        p.unlink()
        return True

    def exists(self, sha: str) -> bool:
        return self._path(sha).exists()
