# Failure triage - dev corpus c268887d1d56

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **2504**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| alert_noise | 1079 | alert_fp 1079 | p:scenario 666, p:layout_table 397, p:headings_synonym 345 |
| retrieval | 559 | retrieval_miss 285, cutoff_drop 274 | p:abbreviate 276, p:headings_synonym 208, p:layout_table 195 |
| ranking | 458 | ranking_miss 458 | p:scenario 180, p:layout_table 165, p:layout_free_text 162 |
| extraction | 295 | dx_spurious 201, ner_miss 60, med_spurious 34 | p:headings_none 198, p:duplicate_lines 154, p:layout_table 138 |
| knowledge_gap | 113 | future_rule 113 | p:scenario 113, p:layout_table 47, p:abbreviate 40 |
| assertion | 0 |  |  |
| units | 0 |  |  |
| rules | 0 |  |  |
| other | 0 |  |  |

## extraction (295)

By area: cardiology 16, dermatology 17, emergency 17, endocrine 13, geriatrics 14, gi 20, infection 21, msk 30, neuro 20, obstetrics 18, oncology 11, paediatrics 35, psych 32, renal 16, respiratory 15

- `rb-dev-endocrine-410100002` dx_spurious: 'Vitamin D deficiency'
- `rb-dev-geriatrics-410100013` dx_spurious: 'Presbycusis'
- `rb-dev-infection-410100040` dx_spurious: 'Dengue fever'

## retrieval (559)

By area: cardiology 32, emergency 61, endocrine 2, geriatrics 22, gi 53, infection 11, msk 11, neuro 35, obstetrics 86, oncology 183, paediatrics 23, psych 14, renal 26

- `rb-dev-renal-410100001` retrieval_miss: 'PKD' -> None (gold Q61.3)
- `rb-dev-gi-410100004` cutoff_drop: 'Diverticulosis of colon' -> K57.90 (gold K57.30)
- `rb-dev-psych-410100006` retrieval_miss: 'OCD' -> None (gold F42.9)

## ranking (458)

By area: endocrine 47, geriatrics 93, gi 69, obstetrics 61, oncology 75, paediatrics 30, renal 41, respiratory 42

- `rb-dev-endocrine-410100002` ranking_miss: 'Vitamin D deficiency' -> E56.9 (gold E55.9)
- `rb-dev-obstetrics-410100008` ranking_miss: 'Anemia complicating pregnancy' -> O99.013 (gold O99.019)
- `rb-dev-oncology-410100009` ranking_miss: 'Multiple myeloma' -> C90.02 (gold C90.00)

## knowledge_gap (113)

By area: cardiology 17, emergency 18, geriatrics 24, gi 17, obstetrics 15, psych 16, renal 6

- `rb-dev-obstetrics-410100023` future_rule: pregnancy_test_teratogen ['Warfarin'] >= contraindicated
- `rb-dev-psych-410100081` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major
- `rb-dev-geriatrics-410100103` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major

## alert_noise (1079)

By area: cardiology 126, dermatology 47, emergency 110, endocrine 74, geriatrics 41, gi 63, infection 67, msk 116, neuro 48, obstetrics 72, oncology 55, paediatrics 46, psych 82, renal 78, respiratory 54

- `rb-dev-endocrine-410100002` alert_fp: drug_drug_interaction info ['Atorvastatin', 'Montelukast']
- `rb-dev-respiratory-410100003` alert_fp: drug_drug_interaction info ['Cetirizine', 'Propranolol']
- `rb-dev-obstetrics-410100008` alert_fp: drug_disease_contraindication contraindicated ['Lisinopril']
