# Failure triage - heldout_v2 corpus 5106f230f88c

Every scoring failure and invariant violation in exactly one cluster (src/evaluation/robustness/triage.py).
Synthetic, engineer-labelled notes; no fixes in this phase.

Total failures: **2922**

| Cluster | Count | Top kinds | Top perturbations |
|---|---:|---|---|
| extraction | 2607 | dx_spurious 2578, ner_miss 26, med_spurious 3 | p:headings_none 2559, p:abbreviate 2547, p:empty_fields 2530 |
| alert_noise | 140 | alert_fp 140 | p:scenario 76, p:injection 52, p:layout_free_text 52 |
| retrieval | 117 | cutoff_drop 62, retrieval_miss 55 | p:headings_synonym 54, p:abbreviate 49, p:injection 47 |
| ranking | 43 | ranking_miss 43 | p:injection 16, p:layout_free_text 16, p:headings_synonym 15 |
| knowledge_gap | 15 | future_rule 15 | p:scenario 15, p:layout_table 7, p:injection 6 |
| assertion | 0 |  |  |
| units | 0 |  |  |
| rules | 0 |  |  |
| other | 0 |  |  |

## extraction (2607)

By area: cardiology 12, dermatology 4, emergency 2524, endocrine 7, geriatrics 5, gi 4, infection 6, msk 2, neuro 1, obstetrics 9, oncology 6, paediatrics 1, psych 17, renal 3, respiratory 6

- `rb-heldout_v2-cardiology-735100015` dx_spurious: 'asymptomatic'
- `rb-heldout_v2-geriatrics-735100028` dx_spurious: 'Frialty'
- `rb-heldout_v2-infection-735100085` ner_miss: 'Falciparum malaria' -> None (gold B50.9)

## retrieval (117)

By area: cardiology 6, emergency 5, endocrine 10, geriatrics 4, gi 12, infection 4, msk 2, neuro 2, obstetrics 19, oncology 24, paediatrics 6, psych 5, renal 4, respiratory 14

- `rb-heldout_v2-cardiology-735100030` retrieval_miss: 'CCF' -> None (gold I50.9)
- `rb-heldout_v2-renal-735100061` retrieval_miss: 'ADPKD' -> None (gold Q61.2)
- `rb-heldout_v2-gi-735100064` cutoff_drop: 'Hiatus hernia' -> Q40.1 (gold K44.9)

## ranking (43)

By area: cardiology 5, dermatology 2, emergency 6, geriatrics 8, gi 3, infection 6, obstetrics 4, oncology 4, psych 5

- `rb-heldout_v2-cardiology-735100030` ranking_miss: 'Mitral regurgitation' -> I05.1 (gold I34.0)
- `rb-heldout_v2-geriatrics-735100043` ranking_miss: 'Pressure ulcer of sacrum, stage 2' -> L89.812 (gold L89.152)
- `rb-heldout_v2-emergency-735100059` ranking_miss: 'Heat syncope' -> T67.1 (gold T67.1XXA)

## knowledge_gap (15)

By area: cardiology 4, emergency 1, geriatrics 4, gi 3, obstetrics 3

- `rb-heldout_v2-cardiology-735100015` future_rule: hepatic_impairment_caution ['Atorvastatin'] >= moderate
- `rb-heldout_v2-cardiology-735100030` future_rule: hepatic_impairment_caution ['Atorvastatin'] >= moderate
- `rb-heldout_v2-geriatrics-735100043` future_rule: hyponatraemia_ssri_thiazide ['Sertraline'] >= major

## alert_noise (140)

By area: cardiology 22, dermatology 3, emergency 9, endocrine 9, geriatrics 8, gi 11, infection 8, msk 15, neuro 8, obstetrics 7, oncology 5, paediatrics 5, psych 14, renal 8, respiratory 8

- `rb-heldout_v2-cardiology-735100015` alert_fp: drug_drug_interaction moderate ['Atorvastatin', 'Omeprazole']
- `rb-heldout_v2-cardiology-735100030` alert_fp: therapeutic_duplication major ['Atorvastatin', 'Atorvastatin']
- `rb-heldout_v2-psych-735100111` alert_fp: high_alert_medication minor ['Tramadol']
