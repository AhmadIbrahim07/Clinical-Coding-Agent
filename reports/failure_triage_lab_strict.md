# Failure triage - dev corpus 6e4c234cae9b

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **2064**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| alert_noise | 934 | alert_fp 934 | p:lab_truth 934, p:scenario 530, p:layout_free_text 333 |
| retrieval | 485 | retrieval_miss 275, cutoff_drop 210 | p:lab_truth 485, p:abbreviate 251, p:headings_synonym 218 |
| ranking | 423 | ranking_miss 423 | p:lab_truth 423, p:scenario 151, p:layout_table 148 |
| extraction | 222 | dx_spurious 175, ner_miss 47 | p:lab_truth 222, p:headings_none 133, p:duplicate_lines 131 |
| assertion | 0 |  |  |
| units | 0 |  |  |
| rules | 0 |  |  |
| knowledge_gap | 0 |  |  |
| other | 0 |  |  |

## extraction (222)

By area: cardiology 16, dermatology 16, emergency 12, endocrine 13, geriatrics 16, gi 10, infection 11, msk 14, neuro 17, obstetrics 19, oncology 12, paediatrics 19, psych 22, renal 16, respiratory 9

- `rb-dev-msk-420100011` dx_spurious: 'Low back pain'
- `rb-dev-cardiology-420100015` ner_miss: 'PVD' -> None (gold I73.9)
- `rb-dev-endocrine-420100032` dx_spurious: 'Type 1 diabetes mellitus without complications'

## retrieval (485)

By area: cardiology 25, emergency 54, endocrine 1, geriatrics 26, gi 53, infection 18, msk 14, neuro 32, obstetrics 15, oncology 166, paediatrics 28, psych 23, renal 30

- `rb-dev-gi-420100004` cutoff_drop: 'Diverticulosis of colon' -> K57.90 (gold K57.30)
- `rb-dev-emergency-420100014` cutoff_drop: 'Heat exhaustion' -> T67.5 (gold T67.5XXA)
- `rb-dev-obstetrics-420100023` cutoff_drop: 'Gestational diaebtes mellitus' -> O24.4 (gold O24.419)

## ranking (423)

By area: endocrine 53, geriatrics 75, gi 49, obstetrics 65, oncology 88, renal 43, respiratory 50

- `rb-dev-endocrine-420100002` ranking_miss: 'Vitamin D deficiency' -> E56.9 (gold E55.9)
- `rb-dev-gi-420100004` ranking_miss: 'Peptic ulcer disease' -> K25.9 (gold K27.9)
- `rb-dev-oncology-420100009` ranking_miss: 'Chronic lymphocytic leukemia' -> C91.12 (gold C91.10)

## alert_noise (934)

By area: cardiology 88, dermatology 57, emergency 59, endocrine 67, geriatrics 64, gi 59, infection 73, msk 106, neuro 57, obstetrics 27, oncology 50, paediatrics 46, psych 58, renal 63, respiratory 60

- `rb-dev-renal-420100001` alert_fp: drug_drug_interaction info ['Atorvastatin', 'Montelukast']
- `rb-dev-endocrine-420100002` alert_fp: drug_drug_interaction info ['Montelukast', 'Pantoprazole']
- `rb-dev-gi-420100004` alert_fp: drug_drug_interaction info ['Cetirizine', 'Ibuprofen']
