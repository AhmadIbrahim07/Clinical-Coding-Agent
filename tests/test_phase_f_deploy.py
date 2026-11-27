"""
Phase F10: deployment files (Dockerfile, compose, CI). Docker is not available on the build
machine, so these are static checks of the properties that matter; the image itself still has
to be built and run once on a machine with Docker.
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_image_runs_unprivileged_without_reload():
    assert "\nUSER appuser" in DOCKERFILE
    assert "--reload" not in DOCKERFILE and "HEALTHCHECK" in DOCKERFILE
    assert "CLINICAL_AGENT_ENVIRONMENT=production" in DOCKERFILE
    assert "JWT_SECRET=" not in DOCKERFILE.replace("CLINICAL_AGENT_JWT_SECRET,", "")   # no secret baked in


def test_runtime_data_and_secrets_stay_out_of_the_image():
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for p in ("audit_logs/", "data/runtime/", "data/raw/", ".env", "tests/"):
        assert p in ignore


def test_compose_requires_secret_and_scanner():
    c = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    env = c["services"]["agent"]["environment"]
    assert env["CLINICAL_AGENT_JWT_SECRET"].startswith("${CLINICAL_AGENT_JWT_SECRET:?")
    assert env["CLINICAL_AGENT_CLAMD_HOST"] == "clamav" and "clamav" in c["services"]
    assert c["services"]["agent"]["ports"][0].startswith("127.0.0.1:")


def test_ci_runs_tests_audit_and_sbom():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    steps = " ".join(str(s.get("run", "")) for job in ci["jobs"].values() for s in job["steps"])
    assert "pytest tests" in steps and "pip-audit" in steps and "cyclonedx-py" in steps
    assert ci["permissions"] == {"contents": "read"}


def test_requirements_cover_new_imports():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for pkg in ("python-docx", "opencv-python-headless", "pdfplumber", "rapidocr"):
        assert pkg in req


def test_g7_compose_uses_postgres_and_database_audit_chain():
    c = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    env = c["services"]["agent"]["environment"]
    assert env["CLINICAL_AGENT_DATABASE_URL"].startswith("postgresql+psycopg://")
    # Phase H: the agent connects as the restricted application role, not the owner login
    assert "cds_app:${CLINICAL_AGENT_DB_APP_PASSWORD:?" in env["CLINICAL_AGENT_DATABASE_URL"]
    assert env["CLINICAL_AGENT_AUDIT_BACKEND"] == "database"
    assert "ports" not in c["services"]["postgres"]                     # not exposed to the host


def test_g7_ci_runs_the_suite_on_postgres():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["postgres"]
    assert job["services"]["postgres"]["image"].startswith("postgres:")
    env = next(s["env"] for s in job["steps"] if "pytest" in str(s.get("run", "")))
    assert env["CLINICAL_AGENT_DATABASE_URL"].startswith("postgresql+psycopg://")
