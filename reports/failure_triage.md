# Failure triage - dev corpus c268887d1d56

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **2916**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| alert_noise | 1126 | alert_fp 1105, I8 21 | p:scenario 712, p:layout_table 418, p:headings_synonym 356 |
| retrieval | 663 | retrieval_miss 345, cutoff_drop 318 | p:abbreviate 297, p:headings_synonym 235, p:layout_table 232 |
| ranking | 636 | ranking_miss 636 | p:scenario 255, p:layout_table 221, p:headings_synonym 216 |
| extraction | 378 | dx_spurious 280, ner_miss 61, med_spurious 37 | p:headings_none 281, p:layout_table 181, p:duplicate_lines 170 |
| knowledge_gap | 113 | future_rule 113 | p:scenario 113, p:layout_table 47, p:abbreviate 40 |
| assertion | 0 |  |  |
| units | 0 |  |  |
| rules | 0 |  |  |
| other | 0 |  |  |

## extraction (378)

By area: cardiology 17, dermatology 29, emergency 30, endocrine 13, geriatrics 17, gi 26, infection 22, msk 38, neuro 21, obstetrics 24, oncology 14, paediatrics 43, psych 37, renal 25, respiratory 22

- `rb-dev-endocrine-410100002` dx_spurious: 'Vitamin D deficiency'
- `rb-dev-geriatrics-410100013` dx_spurious: 'Presbycusis'
- `rb-dev-infection-410100040` dx_spurious: 'Dengue fever'

## retrieval (663)

By area: cardiology 92, emergency 61, endocrine 2, geriatrics 22, gi 92, infection 11, msk 16, neuro 35, obstetrics 86, oncology 183, paediatrics 23, psych 14, renal 26

- `rb-dev-cardiology-410100000` retrieval_miss: 'Varicose veins of lower limbs' -> I83.812 (gold I83.90)
- `rb-dev-renal-410100001` retrieval_miss: 'PKD' -> None (gold Q61.3)
- `rb-dev-gi-410100004` cutoff_drop: 'Diverticulosis of colon' -> K57.90 (gold K57.30)

## ranking (636)

By area: endocrine 47, geriatrics 152, gi 69, msk 83, neuro 36, obstetrics 61, oncology 75, paediatrics 30, renal 41, respiratory 42

- `rb-dev-endocrine-410100002` ranking_miss: 'Vitamin D deficiency' -> E56.9 (gold E55.9)
- `rb-dev-obstetrics-410100008` ranking_miss: 'Anemia complicating pregnancy' -> O99.013 (gold O99.019)
- `rb-dev-oncology-410100009` ranking_miss: 'Multiple myeloma' -> C90.02 (gold C90.00)

## knowledge_gap (113)

By area: cardiology 17, emergency 18, geriatrics 24, gi 17, obstetrics 15, psych 16, renal 6

- `rb-dev-obstetrics-410100023` future_rule: pregnancy_test_teratogen ['Warfarin'] >= contraindicated
- `rb-dev-psych-410100081` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major
- `rb-dev-geriatrics-410100103` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major

## alert_noise (1126)

By area: cardiology 130, dermatology 47, emergency 135, endocrine 74, geriatrics 41, gi 63, infection 67, msk 116, neuro 48, obstetrics 72, oncology 55, paediatrics 46, psych 100, renal 78, respiratory 54

- `rb-dev-endocrine-410100002` alert_fp: drug_drug_interaction moderate ['Atorvastatin', 'Montelukast']
- `rb-dev-respiratory-410100003` alert_fp: drug_drug_interaction moderate ['Cetirizine', 'Propranolol']
- `rb-dev-obstetrics-410100008` alert_fp: drug_disease_contraindication contraindicated ['Lisinopril']
