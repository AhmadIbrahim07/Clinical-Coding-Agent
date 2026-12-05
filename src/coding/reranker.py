"""
ICD combination-code resolution and sequencing (C3).

Named CombinationResolver: it resolves combination codes and sequences them; it does NOT rerank
retrieval candidates (that is src/coding/cross_encoder.py). Combination codes come from the
data-driven CombinationEngine (data/coding/combination_rules.json + official 'Use additional code'
notes) and sequencing from src.coding.sequencing - no hard-coded clinical if-statements.

`ICDReranker` and `rerank_and_resolve_combinations` are kept as backwards-compatible aliases.
"""

from typing import List

from src.coding.combination import CombinationEngine
from src.coding.sequencing import sequence
from src.schemas.canonical import CodedDiagnosis
from src.terminology.loader import get_icd_catalog


class CombinationResolver:
    def __init__(self):
        self.catalog = get_icd_catalog()
        self.engine = CombinationEngine()

    def resolve_combinations(self, diagnoses: List[CodedDiagnosis], catalog=None) -> List[CodedDiagnosis]:
        cat = catalog if catalog is not None else self.catalog.current
        from src.coding.retriever import ICDRetriever
        retriever = ICDRetriever()
        self.engine.apply(diagnoses, cat, search=lambda text: retriever._search(cat, text))
        sequence(diagnoses, cat)
        return diagnoses

    # backwards-compatible name
    rerank_and_resolve_combinations = resolve_combinations


ICDReranker = CombinationResolver      # backwards-compatible alias
