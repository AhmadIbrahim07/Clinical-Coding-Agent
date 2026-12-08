"""
List every rule -> OCG section mapping with the heading actually found in the parsed guideline PDF
(docs/adr/0005-guideline-rag.md). MISMATCH / NOT_FOUND mappings are never shown to reviewers.

    python scripts/ocg_mapping_report.py      -> reports/ocg_citation_map.md (+ .json)
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from src.knowledge import citations
    from src.knowledge.guidelines import GuidelineRetriever
    r = GuidelineRetriever()
    if not r.available():
        raise SystemExit(r.status())
    rows = citations.mapping_report(r)
    (ROOT / "reports" / "ocg_citation_map.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8",
                                                            newline="\n")
    e = r.entry
    lines = ["# OCG citation map: rule -> guideline section", "",
             f"Source: {e.get('source_pdf')} (sha256 {e.get('source_sha256', '')[:12]}..., {e.get('pages')} pages), "
             f"edition {e.get('edition')}, {e.get('count')} sections.", "",
             "Each rule's mapping with the heading found in the parsed PDF. **MISMATCH** = the heading does not "
             "contain the words the intended rule expects; **NOT_FOUND** = no such section. Both are never shown "
             "to reviewers (skipped, not guessed). Please check every OK line too.", "",
             "| Status | Rule (key) | Section | Heading found in the PDF | Page | Expected words |", "|---|---|---|---|---|---|"]
    for x in rows:
        st = x["status"] if x["status"] == "OK" else f"**{x['status']}**"
        key = x["key"] + (f" ({x['rule_text']})" if x.get("rule_text") else "")
        lines.append(f"| {st} | {key} | {x['section_id']} | {x['heading'] or '-'} | {x['page'] or '-'} | "
                     f"{', '.join(x['expect'])} |")
    (ROOT / "reports" / "ocg_citation_map.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
