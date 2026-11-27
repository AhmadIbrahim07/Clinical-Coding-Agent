"""
Pytest session setup. Must run before `src.config` is imported:
- audit records, the database, the raw-document store and generated secrets go to a fresh
  temporary directory, so test runs never touch the project's audit_logs/ or data/runtime/.
"""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="clinical-agent-test-")
os.environ.setdefault("CLINICAL_AGENT_AUDIT_LOG_DIR", os.path.join(_tmp, "audit"))
os.environ.setdefault("CLINICAL_AGENT_RUNTIME_DIR", os.path.join(_tmp, "runtime"))
os.environ.setdefault("CLINICAL_AGENT_ENVIRONMENT", "test")
