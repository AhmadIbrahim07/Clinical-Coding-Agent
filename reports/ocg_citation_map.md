# OCG citation map: rule -> guideline section

Source: data/raw/guidelines/icd10cm-guidelines-fy2027.pdf (sha256 1f0065b609b6..., 121 pages), edition FY2027, 479 sections.

Each rule's mapping with the heading found in the parsed PDF. **MISMATCH** = the heading does not contain the words the intended rule expects; **NOT_FOUND** = no such section. Both are never shown to reviewers (skipped, not guessed). Please check every OK line too.

| Status | Rule (key) | Section | Heading found in the PDF | Page | Expected words |
|---|---|---|---|---|---|
| OK | EXCLUDES1 | I.A.12.a | Excludes1 | 9 | excludes1 |
| OK | CODE_FIRST | I.A.13 | Etiology/manifestation convention (“code first”, “use additional code” and “in diseases classified elsewhere” notes) | 10 | etiology, manifestation, code first |
| OK | USE_ADDITIONAL_CODE | I.A.13 | Etiology/manifestation convention (“code first”, “use additional code” and “in diseases classified elsewhere” notes) | 10 | etiology, manifestation, use additional code |
| OK | symptom_integral | I.B.5 | Conditions that are an integral part of a disease process | 13 | integral, disease process |
| OK | symptom_not_principal | IV.D | Codes that describe symptoms and signs | 113 | symptoms, signs |
| OK | diabetes_type_default | I.C.4.a.2 | Type of diabetes mellitus not documented | 40 | type, diabetes, not documented |
| **MISMATCH** | age_sex_edit | I.C.16.a.4 | Use of Chapter 16 Codes after the Perinatal Period | 72 | age, sex |
| OK | uncertain_diagnosis | IV.H | Uncertain diagnosis | 114 | uncertain |
| OK | combination:COMB-HTN-HF-CKD:I.C.9.a.3 (ICD-10-CM OCG I.C.9.a.3 Hypertensive heart and chronic kidney disease) | I.C.9.a.3 | Hypertensive Heart and Chronic Kidney Disease | 51 | hypertensive heart chronic kidney disease |
| OK | combination:COMB-HTN-CKD:I.C.9.a.2 (ICD-10-CM OCG I.C.9.a.2 Hypertensive chronic kidney disease (causal relationship presumed)) | I.C.9.a.2 | Hypertensive Chronic Kidney Disease | 50 | hypertensive chronic kidney disease |
| OK | combination:COMB-HTN-HF:I.C.9.a.1 (ICD-10-CM OCG I.C.9.a.1 Hypertension with heart disease (causal relationship presumed)) | I.C.9.a.1 | Hypertension with Heart Disease | 50 | hypertension with heart disease |
| OK | combination:COMB-DM2-CKD:I.A.15 (ICD-10-CM OCG I.A.15 'With' convention) | I.A.15 | “With” | 11 | with convention |
| OK | combination:COMB-DM2-CKD:I.C.4.a (I.C.4.a Diabetes mellitus) | I.C.4.a | Diabetes mellitus | 39 | diabetes mellitus |
| OK | combination:COMB-DM1-CKD:I.A.15 (ICD-10-CM OCG I.A.15 'With' convention) | I.A.15 | “With” | 11 | with convention |
| OK | combination:COMB-DM1-CKD:I.C.4.a (I.C.4.a Diabetes mellitus) | I.C.4.a | Diabetes mellitus | 39 | diabetes mellitus |
