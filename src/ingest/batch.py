"""
File / batch import (BR-040): every file in a folder goes through the same checks as an upload
(size limit, type by content, write-once store, idempotency by checksum) and is then queued, or
processed immediately with --process.

    python -m src.ingest.batch --dir inbox/ --tenant clinic_a --user batch.importer [--process]

The report lists each file with its document id and status. It is printed to the console only;
the audit log records counts and checksums, never file names (they can contain patient names).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List

from src.audit.logger import get_audit_logger
from src.config import settings
from src.ocr.processor import sniff_file_type
from src.security import malware


def import_folder(folder, *, tenant_id: str, submitted_by: str, process: bool = False,
                  service=None) -> List[Dict]:
    from src.storage.documents import DocumentService
    svc = service or DocumentService()
    audit = get_audit_logger()
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    report = []
    for path in sorted(p for p in Path(folder).iterdir() if p.is_file()):
        entry: Dict = {"file": path.name}
        if path.stat().st_size > limit:
            entry["status"] = "rejected_too_large"
        elif path.stat().st_size == 0:
            entry["status"] = "rejected_empty"
        else:
            data = path.read_bytes()
            kind = sniff_file_type(data)
            verdict = None
            if kind is not None:
                try:
                    r = malware.scan(data, kind)
                    verdict = f"{r['scanner']}:{r['result']}"
                except malware.Infected as e:
                    entry["status"] = "rejected_malware"
                    audit.log_event("UPLOAD_REJECTED_MALWARE", None, {"signature": e.signature, "scanner": e.scanner,
                                                                      "channel": "batch"}, user_id=submitted_by)
                except malware.ActiveContent:
                    entry["status"] = "rejected_active_content"
                except malware.ScanError:
                    entry["status"] = "deferred_scanner_unavailable"     # fail closed; retry the run later
            if kind is None:
                entry["status"] = "rejected_unsupported_type"
            elif verdict is not None:
                doc, created = svc.ingest(data, tenant_id=tenant_id, content_type=kind, submitted_by=submitted_by,
                                          filename=path.name)
                audit.log_event("DOCUMENT_RECEIVED", doc.id, {"input_sha256": doc.sha256, "bytes": doc.size_bytes,
                                                              "duplicate": not created, "content_type": kind,
                                                              "channel": "batch", "malware_scan": verdict},
                                user_id=submitted_by)
                if created and process:
                    svc.process_now(doc.id, worker_id="batch")
                doc = svc.get(doc.id, tenant_id)
                entry.update(document_id=doc.id, type=kind, duplicate=not created, status=doc.status)
        report.append(entry)
    audit.log_event("BATCH_IMPORT", None, {"files": len(report), "accepted": sum("document_id" in r for r in report),
                                           "rejected": sum("document_id" not in r for r in report)},
                    user_id=submitted_by)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.ingest.batch")
    ap.add_argument("--dir", required=True)
    ap.add_argument("--tenant", default=settings.DEFAULT_TENANT_ID)
    ap.add_argument("--user", required=True, help="account the documents are recorded as submitted by")
    ap.add_argument("--process", action="store_true", help="process now instead of leaving them for the worker")
    a = ap.parse_args(argv)
    for row in import_folder(a.dir, tenant_id=a.tenant, submitted_by=a.user, process=a.process):
        print(json.dumps(row))


if __name__ == "__main__":
    main()
