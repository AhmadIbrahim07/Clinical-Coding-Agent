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

# Hypothesis profiles for the robustness property tests (docs/adr/0006-robustness-harness.md):
#   ci   (default) 200 derandomized examples, runs in the normal suite
#   full HYPOTHESIS_PROFILE=full [ROBUSTNESS_EXAMPLES=2000] - local, FY2027 store
try:
    from hypothesis import HealthCheck, settings as _hyp

    _common = dict(deadline=None, database=None, print_blob=True,
                   suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
    _hyp.register_profile("ci", max_examples=200, derandomize=True, **_common)
    _hyp.register_profile("full", max_examples=int(os.environ.get("ROBUSTNESS_EXAMPLES", "2000")), **_common)
    _hyp.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
except ImportError:          # hypothesis is pinned in requirements.txt; tolerate a partial dev env
    pass
