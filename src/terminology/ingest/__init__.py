"""
Terminology / knowledge ingestion (Phase B).

Builders read official source archives from data/raw/ (never committed) and write
versioned SQLite stores to data/build/ plus a manifest. The running service loads
the stores listed in the manifest and can reload them without a redeploy (BR-044).
"""
