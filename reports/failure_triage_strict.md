# Failure triage - dev corpus c268887d1d56

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **2341**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| alert_noise | 1069 | alert_fp 1069 | p:scenario 656, p:layout_table 392, p:headings_synonym 339 |
| retrieval | 480 | retrieval_miss 282, cutoff_drop 198 | p:abbreviate 253, p:headings_synonym 180, p:scenario 167 |
| ranking | 428 | ranking_miss 428 | p:scenario 168, p:layout_table 157, p:headings_none 149 |
| extraction | 251 | dx_spurious 191, ner_miss 60 | p:headings_none 160, p:duplicate_lines 146, p:layout_table 118 |
| knowledge_gap | 113 | future_rule 113 | p:scenario 113, p:layout_table 47, p:abbreviate 40 |
| assertion | 0 |  |  |
| units | 0 |  |  |
| rules | 0 |  |  |
| other | 0 |  |  |

## extraction (251)

By area: cardiology 15, dermatology 16, emergency 11, endocrine 12, geriatrics 11, gi 15, infection 21, msk 25, neuro 17, obstetrics 13, oncology 9, paediatrics 28, psych 30, renal 15, respiratory 13

- `rb-dev-endocrine-410100002` dx_spurious: 'Vitamin D deficiency'
- `rb-dev-geriatrics-410100013` dx_spurious: 'Presbycusis'
- `rb-dev-infection-410100040` dx_spurious: 'Dengue fever'

## retrieval (480)

By area: cardiology 32, emergency 61, endocrine 2, geriatrics 22, gi 53, infection 11, msk 10, neuro 34, obstetrics 14, oncology 182, paediatrics 19, psych 14, renal 26

- `rb-dev-renal-410100001` retrieval_miss: 'PKD' -> None (gold Q61.3)
- `rb-dev-gi-410100004` cutoff_drop: 'Diverticulosis of colon' -> K57.90 (gold K57.30)
- `rb-dev-psych-410100006` retrieval_miss: 'OCD' -> None (gold F42.9)

## ranking (428)

By area: endocrine 47, geriatrics 93, gi 69, obstetrics 61, oncology 75, renal 41, respiratory 42

- `rb-dev-endocrine-410100002` ranking_miss: 'Vitamin D deficiency' -> E56.9 (gold E55.9)
- `rb-dev-obstetrics-410100008` ranking_miss: 'Anemia complicating pregnancy' -> O99.013 (gold O99.019)
- `rb-dev-oncology-410100009` ranking_miss: 'Multiple myeloma' -> C90.02 (gold C90.00)

## knowledge_gap (113)

By area: cardiology 17, emergency 18, geriatrics 24, gi 17, obstetrics 15, psych 16, renal 6

- `rb-dev-obstetrics-410100023` future_rule: pregnancy_test_teratogen ['Warfarin'] >= contraindicated
- `rb-dev-psych-410100081` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major
- `rb-dev-geriatrics-410100103` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major

## alert_noise (1069)

By area: cardiology 121, dermatology 47, emergency 110, endocrine 49, geriatrics 65, gi 80, infection 67, msk 94, neuro 48, obstetrics 64, oncology 55, paediatrics 46, psych 98, renal 71, respiratory 54

- `rb-dev-endocrine-410100002` alert_fp: drug_drug_interaction info ['Atorvastatin', 'Montelukast']
- `rb-dev-respiratory-410100003` alert_fp: drug_drug_interaction info ['Cetirizine', 'Propranolol']
- `rb-dev-obstetrics-410100008` alert_fp: drug_disease_contraindication contraindicated ['Lisinopril']
