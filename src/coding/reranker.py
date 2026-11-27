"""
ICD candidate reranker / combination resolver (C3).

Thin wrapper kept for API compatibility: combination codes come from the data-driven
CombinationEngine (data/coding/combination_rules.json + official 'Use additional code' notes)
and sequencing from src.coding.sequencing - no hard-coded clinical if-statements.
"""

from typing import List

from src.coding.combination import CombinationEngine
from src.coding.sequencing import sequence
from src.schemas.canonical import CodedDiagnosis
from src.terminology.loader import get_icd_catalog


class ICDReranker:
    def __init__(self):
        self.catalog = get_icd_catalog()
        self.engine = CombinationEngine()

    def rerank_and_resolve_combinations(self, diagnoses: List[CodedDiagnosis], catalog=None) -> List[CodedDiagnosis]:
        cat = catalog if catalog is not None else self.catalog.current
        from src.coding.retriever import ICDRetriever
        retriever = ICDRetriever()
        self.engine.apply(diagnoses, cat, search=lambda text: retriever._search(cat, text))
        sequence(diagnoses, cat)
        return diagnoses
