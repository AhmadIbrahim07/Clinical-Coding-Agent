"""
Constrained ICD code selector (C2).

Default: deterministic - the retrieval/rerank order stands. When LLM_CODE_SELECTOR is enabled,
an LLM is asked n times (temperature 0, self-consistency) to choose ONE code from the retrieved
candidates and to quote its evidence from the document. Each reply is validated:
  - code must be in the candidate set (or NONE) - anything else is rejected (rule 1);
  - evidence_span must be an exact (case-insensitive) substring of the document text.
The majority valid code is moved to rank 1; its vote share is recorded as the
`self_consistency` confidence feature. If no reply is valid the deterministic order is kept
and the diagnosis is flagged `llm_selection_rejected`.
"""

from collections import Counter
from typing import List

from src.config import settings
from src.schemas.canonical import CodedDiagnosis


class CandidateSelector:
    def apply(self, diag: CodedDiagnosis, document_text: str) -> CodedDiagnosis:
        for c in diag.codes:
            c.confidence_features.setdefault("retrieval", c.confidence)
        if not settings.LLM_CODE_SELECTOR or len(diag.codes) < 1:
            return diag
        from src.llm import provider as llm_provider
        from src.llm.prompting import parse_json, selection_prompt
        try:
            prov = llm_provider.get_provider()
            cands = [{"code": c.code, "title": c.title} for c in diag.codes]
            system, user, schema = selection_prompt(diag.concept_text or diag.documented_text, document_text, cands)
            replies: List[str] = prov.complete(system, user, temperature=0, n=settings.LLM_SELF_CONSISTENCY_N,
                                               json_schema=schema)
        except Exception:
            return diag  # selector unavailable: deterministic order stands

        allowed = {c.code for c in diag.codes} | {"NONE"}
        doc_lower = document_text.lower()
        votes: Counter = Counter()
        rationale = {}
        for raw in replies:
            try:
                r = parse_json(raw)
                code, ev = str(r.get("code", "")), str(r.get("evidence_span", "")).strip()
            except Exception:
                continue
            if code not in allowed or (code != "NONE" and (not ev or ev.lower() not in doc_lower)):
                continue
            votes[code] += 1
            rationale.setdefault(code, (str(r.get("rationale", ""))[:500], ev))
        if not votes:
            diag.rule_flags.append("llm_selection_rejected")
            return diag
        winner, n_win = votes.most_common(1)[0]
        share = n_win / max(1, len(replies))
        if winner == "NONE":
            diag.rule_flags.append("llm_selector_none_supported")
            return diag
        chosen = next(c for c in diag.codes if c.code == winner)
        diag.codes.remove(chosen)
        diag.codes.insert(0, chosen)
        chosen.confidence_features["self_consistency"] = round(share, 3)
        why, ev = rationale[winner]
        chosen.rationale = f"LLM selector ({n_win}/{len(replies)} agree; evidence: \"{ev}\"): {why}"
        for i, c in enumerate(diag.codes, 1):
            c.rank = i
        return diag
