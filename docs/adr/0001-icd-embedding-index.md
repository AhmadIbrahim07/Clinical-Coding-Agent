# ADR 0001: Storage for the ICD embedding index

- Status: accepted
- Date: 2026-12-04
- Context: an embedding channel for ICD retrieval (`src/coding/hybrid.py`); fastembed 0.9.1 with
  BAAI/bge-small-en-v1.5 (384 dimensions, ONNX, CPU only). It runs on a Lenovo T460s with no GPU.

## Decision

Store each edition's vectors as a NumPy matrix next to the edition's SQLite store, and search it by
exact brute force with NumPy:

- `data/build/<edition-db-stem>.emb.npy`: float16, rows L2-normalised (cosine = dot product)
- `data/build/<edition-db-stem>.emb.codes.json`: row number -> ICD code
- `data/build/manifest.json`, under the edition: model, model source and file sha256, dimension,
  fastembed version, build date, row count, and the sha256 of the codes file and of the edition
  database. The score thresholds are query-side and live in config (ADR 0002, revision 2).

Only billable codes are embedded, and only for ICD-10-CM FY2027 for now. Other editions have no
index: the retriever reports "index not built" and uses the lexical channels.

## Why

- **Size.** FY2027 has about 75,000 billable codes. That's 75k x 384 x 2 bytes, about 58 MB on
  disk (115 MB as float32 in memory). One exact search is a single matrix-vector product, about
  10 ms on the T460s. An approximate index buys nothing at this size.
- **Exact results.** Brute force has no approximate-search recall loss, so evaluation numbers
  reflect the model, not the index.
- **No new native dependency.** NumPy is already pinned (2.3.2). The same file works on Windows,
  Linux CI and Docker.
- **Safety checks are simple.** Before searching, the retriever checks that the codes-file hash,
  the edition-database hash, the model name and the dimension all match the manifest. On any
  mismatch the channel is switched off and its status says why.

## Rejected

- **sqlite-vec.** It is pre-1.0, needs SQLite extension loading (often disabled in Windows Python
  builds), and ships a native binary per platform. Its search is brute force too, so it is no faster.
- **FAISS (faiss-cpu).** A large native wheel. `IndexFlatIP` is the same maths as the NumPy product
  at this size. We would only need its approximate indexes above about 1M vectors.

## Revisit when

- the index grows past about 1M vectors (for example, every edition loaded at once plus SNOMED CT), or
- P95 retrieval latency becomes a problem (the target is 15 s per document; this adds milliseconds).
