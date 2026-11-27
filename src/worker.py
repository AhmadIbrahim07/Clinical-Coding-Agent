"""Standalone queue worker: `python -m src.worker` (D1). Use with PROCESSING_MODE=async and
WORKER_IN_PROCESS=false to run processing separately from the API."""

import signal

from src.storage.documents import DocumentService, Worker


def main():
    w = Worker(DocumentService())
    signal.signal(signal.SIGINT, lambda *_: w.stop())
    print(f"[worker] {w.worker_id} started")
    w._loop()


if __name__ == "__main__":
    main()
