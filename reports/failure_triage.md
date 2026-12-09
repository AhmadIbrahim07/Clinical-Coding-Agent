# Failure triage - dev corpus c268887d1d56

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **5715**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| extraction | 1968 | ner_miss 1382, dx_spurious 419, I11 74 | p:layout_free_text 1344, p:scenario 804, p:headings_none 704 |
| assertion | 1411 | I9 722, assertion_wrong 605, I5 84 | p:layout_table 771, p:layout_free_text 611, p:headings_synonym 601 |
| alert_noise | 1101 | alert_fp 1080, I8 21 | p:scenario 694, p:layout_table 402, p:headings_synonym 353 |
| retrieval | 703 | cutoff_drop 353, retrieval_miss 316, I4 34 | p:layout_table 340, p:headings_synonym 283, p:abbreviate 263 |
| ranking | 292 | ranking_miss 292 | p:headings_none 142, p:scenario 114, p:shuffle_sections 81 |
| knowledge_gap | 113 | future_rule 113 | p:scenario 113, p:layout_table 47, p:abbreviate 40 |
| units | 111 | lab_scale 111 | p:units_si 85, p:layout_table 43, p:shuffle_sections 41 |
| rules | 16 | I10 16 | p:contradiction 16, p:headings_none 9, p:layout_free_text 8 |
| other | 0 |  |  |

## extraction (1968)

By area: cardiology 133, dermatology 112, emergency 113, endocrine 123, geriatrics 141, gi 167, infection 126, msk 121, neuro 119, obstetrics 127, oncology 111, paediatrics 144, psych 143, renal 138, respiratory 150

- `rb-dev-cardiology-410100000` ner_miss: 'Atrial flutter' -> None (gold I48.92)
- `rb-dev-respiratory-410100003` dx_spurious: 'Complaints:'
- `rb-dev-paediatrics-410100007` ner_miss: 'Diaepr dermatitis' -> None (gold L22)

## assertion (1411)

By area: cardiology 99, dermatology 86, emergency 79, endocrine 100, geriatrics 110, gi 71, infection 89, msk 93, neuro 100, obstetrics 89, oncology 95, paediatrics 97, psych 90, renal 87, respiratory 126

- `rb-dev-cardiology-410100000` I9: family mention 'Family history of Mitral valve prolapse' read as present
- `rb-dev-dermatology-410100012` I9: possible mention 'Suspected Acne vulgaris' read as present
- `rb-dev-endocrine-410100017` I9: family mention 'Family history of Prediabetes' read as present

## units (111)

By area: cardiology 7, dermatology 10, emergency 9, endocrine 8, geriatrics 8, gi 5, infection 12, msk 8, neuro 2, obstetrics 4, oncology 5, paediatrics 11, psych 10, renal 5, respiratory 7

- `rb-dev-respiratory-410100018` lab_scale: 'HbA1c 43 mmol/mol' stored as hba1c=43.0 (% scale)
- `rb-dev-geriatrics-410100058` lab_scale: 'HbA1c 39 mmol/mol' stored as hba1c=39.0 (% scale)
- `rb-dev-oncology-410100084` lab_scale: 'HbA1c 33 mmol/mol' stored as hba1c=33.0 (% scale)

## retrieval (703)

By area: cardiology 62, dermatology 15, emergency 89, endocrine 20, geriatrics 48, gi 80, infection 17, msk 33, neuro 29, obstetrics 77, oncology 145, paediatrics 28, psych 9, renal 43, respiratory 8

- `rb-dev-renal-410100001` retrieval_miss: 'PKD' -> None (gold Q61.3)
- `rb-dev-psych-410100006` retrieval_miss: 'OCD' -> None (gold F42.9)
- `rb-dev-oncology-410100009` retrieval_miss: 'CLL' -> None (gold C91.10)

## ranking (292)

By area: endocrine 21, geriatrics 53, gi 40, msk 51, neuro 19, obstetrics 33, oncology 33, paediatrics 15, psych 2, renal 10, respiratory 15

- `rb-dev-endocrine-410100002` ranking_miss: 'Vitamin D deficiency' -> E56.9 (gold E55.9)
- `rb-dev-gi-410100004` ranking_miss: 'Diverticulosis of colon' -> K57.90 (gold K57.30)
- `rb-dev-obstetrics-410100008` ranking_miss: 'Anemia complicating pregnancy' -> O99.013 (gold O99.019)

## rules (16)

By area: cardiology 2, endocrine 2, infection 4, msk 2, neuro 1, oncology 4, respiratory 1

- `rb-dev-infection-410100190` I10: contradictory note routed to ready_for_quick_approval
- `rb-dev-neuro-410100350` I10: contradictory note routed to ready_for_quick_approval
- `rb-dev-msk-410100476` I10: contradictory note routed to ready_for_quick_approval

## knowledge_gap (113)

By area: cardiology 17, emergency 18, geriatrics 24, gi 17, obstetrics 15, psych 16, renal 6

- `rb-dev-obstetrics-410100023` future_rule: pregnancy_test_teratogen ['Warfarin'] >= contraindicated
- `rb-dev-psych-410100081` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major
- `rb-dev-geriatrics-410100103` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major

## alert_noise (1101)

By area: cardiology 130, dermatology 46, emergency 133, endocrine 74, geriatrics 41, gi 60, infection 65, msk 115, neuro 48, obstetrics 61, oncology 55, paediatrics 45, psych 99, renal 76, respiratory 53

- `rb-dev-endocrine-410100002` alert_fp: drug_drug_interaction moderate ['Atorvastatin', 'Montelukast']
- `rb-dev-respiratory-410100003` alert_fp: drug_drug_interaction moderate ['Cetirizine', 'Propranolol']
- `rb-dev-obstetrics-410100008` alert_fp: drug_disease_contraindication contraindicated ['Lisinopril']
