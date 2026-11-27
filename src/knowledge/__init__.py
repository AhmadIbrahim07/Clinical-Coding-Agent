"""
Drug knowledge base built from free US sources and reviewed by a pharmacist (Phase I).

Pipeline: meps (which drugs) -> sources (fetch FDA labels, MED-RT) -> extract (deterministic
candidates with evidence) -> store (pharmacist review queue) -> runtime (approved rules only,
used by the safety checks). Client decision 2026-11-26.
"""
