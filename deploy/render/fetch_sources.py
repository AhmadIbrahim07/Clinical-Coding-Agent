"""
Downloads the public terminology sources for the demo image (Dockerfile.render) into the paths that
data/terminologies/sources.json expects, and checks each file's SHA-256 (a changed upstream file
fails the build instead of silently changing the demo).

    python deploy/render/fetch_sources.py

All files are public, anonymous downloads; none needs a licence acceptance or a login:
- ICD-10-CM FY2026, FY2026 April update and FY2027 (CDC / NCHS, public domain).
- RxNorm Current Prescribable Content 2026-11-02 (NLM; this subset needs no UMLS licence).
DDInter (CC BY-NC-SA) and the WHO ICD-11 map (CC BY-ND, not redistributed) are not included.
"""
import hashlib
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CDC = "https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/ICD10CM"
NLM = "https://download.nlm.nih.gov/rxnorm"

# (url, destination relative to the project root, sha256)
FILES = [
    (f"{CDC}/2026/icd10cm-table%20and%20index-2026.zip", "data/raw/icd10cm/fy2026/icd10cm-table-and-index-2026.zip",
     "de80c60de23fef47105caffa7e7b3f72d813373c791794748e291b812eebd925"),
    (f"{CDC}/2026/icd10cm-Code%20Descriptions-2026.zip", "data/raw/icd10cm/fy2026/icd10cm-code-descriptions-2026.zip",
     "a852eb91b3344ae38476e63816976ee1eeb94dcced7151118324f060e8499f88"),
    (f"{CDC}/2026/icd10cm-addenda-2026.zip", "data/raw/icd10cm/fy2026/icd10cm-addenda-2026.zip",
     "b79dff8c852a8d58014ed41826c20d98f8c3c1d2e78ed24b4687be71df908cbe"),
    (f"{CDC}/2026-update/icd10cm-April-1-2026-XML.zip", "data/raw/icd10cm/fy2026-apr/icd10cm-April-1-2026-XML.zip",
     "0b50672322cd53b222d007fe703e2708dfa3b34f296eb2016bb3cf2109f0fd64"),
    (f"{CDC}/2026-update/icd10cm-table-and-index-April-1-2026.zip",
     "data/raw/icd10cm/fy2026-apr/icd10cm-table-and-index-April-1-2026.zip",
     "4036ae3696e069cb402b89e163dfabe6c85acd2e2174ff0433b760a8befc47a1"),
    (f"{CDC}/2026-update/icd10cm-addenda-April-1-2026.zip", "data/raw/icd10cm/fy2026-apr/icd10cm-addenda-April-1-2026.zip",
     "25370f2b57109bcf80e3f3695dc85c2900e24c8cf7cc03cefd6bcbaa2116b0fc"),
    (f"{CDC}/2027/icd10cm-table-and-index-2027.zip", "data/raw/icd10cm/fy2027/icd10cm-table-and-index-2027.zip",
     "99b5c2be16ff53eab861cc0be4b1dacba27f687b8ff4bc700679944355037ee0"),
    (f"{CDC}/2027/icd10cm-code-descriptions-2027.zip", "data/raw/icd10cm/fy2027/icd10cm-code-descriptions-2027.zip",
     "93e3ad6004badf470c55bfe679b748ae88fd9b2b421851e409eec382c7713b9a"),
    (f"{CDC}/2027/icd10cm-addenda-2027.zip", "data/raw/icd10cm/fy2027/icd10cm-addenda-2027.zip",
     "54067ceae07e6472e7162b84d3e75d6d5a5de9e344870a8573029b0b8778388e"),
    (f"{NLM}/RxNorm_full_prescribe_11022026.zip", "data/raw/rxnorm/prescribe_11022026/RxNorm_full_prescribe_11022026.zip",
     "c742a6c4b2995194aa3479400e08a7c1ad707178bfc80fe9c8cd7afa693ae987"),
]


def fetch(url: str, dest: Path, sha256: str, attempts: int = 3) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for i in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "clinical-agent-demo-build"})
            h = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
                for chunk in iter(lambda: r.read(1 << 20), b""):
                    h.update(chunk)
                    f.write(chunk)
            if h.hexdigest() != sha256:
                raise ValueError(f"checksum mismatch for {url}: got {h.hexdigest()}")
            print(f"[ok] {dest.relative_to(ROOT)} ({dest.stat().st_size:,} bytes)")
            return
        except Exception as e:
            print(f"[retry {i}/{attempts}] {url}: {e}", file=sys.stderr)
            if i == attempts:
                raise
            time.sleep(5 * i)


if __name__ == "__main__":
    for url, rel, sha in FILES:
        fetch(url, ROOT / rel, sha)
