# Failure triage - heldout corpus cc66286198d2

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **5759**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| extraction | 2080 | ner_miss 1512, dx_spurious 387, med_missed 84 | p:layout_free_text 1395, p:headings_none 873, p:scenario 765 |
| assertion | 1327 | I9 667, assertion_wrong 573, I5 87 | p:layout_free_text 678, p:headings_synonym 534, p:layout_table 485 |
| alert_noise | 979 | alert_fp 965, I8 14 | p:scenario 598, p:headings_synonym 336, p:layout_free_text 318 |
| retrieval | 927 | retrieval_miss 641, cutoff_drop 200, I4 86 | p:layout_table 411, p:headings_synonym 330, p:scenario 314 |
| ranking | 212 | ranking_miss 212 | p:headings_none 93, p:scenario 86, p:headings_synonym 69 |
| units | 127 | lab_scale 127 | p:units_si 96, p:layout_table 47, p:shuffle_sections 47 |
| knowledge_gap | 97 | future_rule 97 | p:scenario 97, p:headings_synonym 36, p:layout_table 36 |
| rules | 10 | I10 10 | p:contradiction 10, p:headings_none 7, p:empty_fields 5 |
| other | 0 |  |  |

## extraction (2080)

By area: cardiology 162, dermatology 123, emergency 129, endocrine 127, geriatrics 135, gi 158, infection 161, msk 142, neuro 122, obstetrics 106, oncology 165, paediatrics 138, psych 121, renal 144, respiratory 147

- `rb-heldout-respiratory-990100003` I11: drug_disease_contraindication ['Propranolol'] >= contraindicated: not raised
- `rb-heldout-gi-990100004` ner_miss: 'Esophaigtis' -> None (gold K20.90)
- `rb-heldout-dermatology-990100012` ner_miss: 'Melasma' -> None (gold L81.1)

## assertion (1327)

By area: cardiology 98, dermatology 79, emergency 100, endocrine 100, geriatrics 70, gi 86, infection 85, msk 92, neuro 87, obstetrics 72, oncology 86, paediatrics 90, psych 85, renal 108, respiratory 89

- `rb-heldout-renal-990100001` assertion_wrong: 'Neurogenic bladder' -> None (gold N31.9)
- `rb-heldout-oncology-990100009` I9: family mention 'Father with Pancreatic cancer' read as present
- `rb-heldout-dermatology-990100012` I9: historical mention 'Past Rosacea' read as present

## units (127)

By area: cardiology 8, dermatology 8, emergency 10, endocrine 11, geriatrics 7, gi 16, infection 11, msk 6, neuro 8, obstetrics 9, oncology 6, paediatrics 8, psych 6, renal 8, respiratory 5

- `rb-heldout-cardiology-990100000` lab_scale: 'HbA1c 37 mmol/mol' stored as hba1c=37.0 (% scale)
- `rb-heldout-infection-990100010` lab_scale: 'HbA1c 42 mmol/mol' stored as hba1c=42.0 (% scale)
- `rb-heldout-msk-990100011` lab_scale: 'A1c 39 mmol/mol' stored as hba1c=39.0 (% scale)

## retrieval (927)

By area: cardiology 34, dermatology 7, emergency 254, endocrine 11, geriatrics 113, gi 12, infection 7, msk 70, neuro 8, obstetrics 135, oncology 154, paediatrics 29, psych 15, renal 60, respiratory 18

- `rb-heldout-cardiology-990100000` retrieval_miss: 'AS' -> None (gold I35.0)
- `rb-heldout-obstetrics-990100008` retrieval_miss: 'Placenta previa' -> O44 (gold O44.00)
- `rb-heldout-oncology-990100009` retrieval_miss: 'Bladder\xa0cancer' -> None (gold C67.9)

## ranking (212)

By area: emergency 52, endocrine 41, geriatrics 1, gi 12, paediatrics 34, psych 2, renal 30, respiratory 40

- `rb-heldout-endocrine-990100002` ranking_miss: 'Cushing syndrome' -> E24.8 (gold E24.9)
- `rb-heldout-paediatrics-990100007` ranking_miss: 'Enuresis' -> R32 (gold N39.44)
- `rb-heldout-emergency-990100014` ranking_miss: 'Hypothermia' -> T68 (gold T68.XXXA)

## rules (10)

By area: cardiology 1, dermatology 1, emergency 1, endocrine 1, geriatrics 1, msk 1, neuro 2, oncology 1, psych 1

- `rb-heldout-neuro-990100035` I10: contradictory note routed to ready_for_quick_approval
- `rb-heldout-geriatrics-990100223` I10: contradictory note routed to ready_for_quick_approval
- `rb-heldout-emergency-990100284` I10: contradictory note routed to ready_for_quick_approval

## knowledge_gap (97)

By area: cardiology 17, emergency 17, geriatrics 18, gi 13, obstetrics 16, psych 9, renal 7

- `rb-heldout-cardiology-990100000` future_rule: hyperkalaemia_potassium_raising_drugs ['Lisinopril', 'Spironolactone'] >= major
- `rb-heldout-cardiology-990100030` future_rule: qtc_prolongation ['Amiodarone'] >= major
- `rb-heldout-obstetrics-990100068` future_rule: pregnancy_test_teratogen ['Warfarin'] >= contraindicated

## alert_noise (979)

By area: cardiology 95, dermatology 41, emergency 97, endocrine 66, geriatrics 38, gi 70, infection 72, msk 99, neuro 49, obstetrics 58, oncology 48, paediatrics 42, psych 92, renal 64, respiratory 48

- `rb-heldout-cardiology-990100000` alert_fp: drug_disease_contraindication contraindicated ['Spironolactone']
- `rb-heldout-renal-990100001` alert_fp: drug_drug_interaction moderate ['Montelukast', 'Omeprazole']
- `rb-heldout-psych-990100006` alert_fp: drug_drug_interaction moderate ['Cetirizine', 'Pantoprazole']
