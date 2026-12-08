# Explanation review (openai/gpt-oss-120b, synthetic_dev, first 50 coded diagnoses)

> A valid citation does not mean the cited passage supports the sentence: the validator checks that section ids were provided and that quotes are exact substrings of the note, not entailment. Support must be judged by a human (see the side-by-side review).

| Metric | Value |
|---|---|
| diagnoses | 50 |
| explanations_produced_pct | 74.0 |
| rejected_pct | 26.0 |
| unavailable | 0 |
| sentences_total | 57 |
| sentences_valid_citation_pct | 66.7 |
| drop reasons | {'quote_not_in_note': 9, 'other_code': 10} |
| LLM usage | 45 calls, 6 cache hits, 38870 + 6469 tokens |

## 10 explanations side by side with the cited passages (manual support review)

### 1. E78.5 Hyperlipidemia, unspecified (hard-00001)

**Note span:** "Hyperlipedemia"

**Explanation:**

- The documentation states “Hyperlipedemia”, indicating a hyperlipidemia without specifying type, which aligns with the unspecified category E78.5; “Hyperlipedemia” is used as the source text [note] and the guideline on unspecified codes supports using an unspecified code when the record lacks detail [OCG I.A.9.b]

**Cited passage OCG I.A.9.b: “Unspecified” codes (p. 9)**

> Codes titled “unspecified” are for use when the information in the medical record is insufficient to assign a more specific code. For those categories for which an unspecified code is not provided, the “other specified” code may represent both other and unspecified. See Section I.B.18. Use of Signs/Symptom/Unspecified Codes

Supported? ☐ yes ☐ partly ☐ no

### 2. K64.9 Unspecified hemorrhoids (hard-00001)

**Note span:** "piles"

**Explanation:**

- The documentation records “piles” without specifying type or severity, so an unspecified hemorrhoids code is appropriate [note] "piles" [OCG I.A.9.b]

**Cited passage OCG I.A.9.b: “Unspecified” codes (p. 9)**

> Codes titled “unspecified” are for use when the information in the medical record is insufficient to assign a more specific code. For those categories for which an unspecified code is not provided, the “other specified” code may represent both other and unspecified. See Section I.B.18. Use of Signs/Symptom/Unspecified Codes

Supported? ☐ yes ☐ partly ☐ no

### 3. J30.9 Allergic rhinitis, unspecified (hard-00003)

**Note span:** "Alergic rhinitis"

**Explanation:**

- The code J30.9 Allergic rhinitis, unspecified is appropriate because the documentation states "Alergic rhinitis" indicating an allergic rhinitis without further specification [note]

Supported? ☐ yes ☐ partly ☐ no

### 4. J30.9 Allergic rhinitis, unspecified (hard-00007)

**Note span:** "Allergic rhinitis"

**Explanation:**

- The documentation records "Allergic rhinitis", which directly corresponds to the code J30.9 Allergic rhinitis, unspecified [note]

Supported? ☐ yes ☐ partly ☐ no

### 5. F41.1 Generalized anxiety disorder (hard-00008)

**Note span:** "Generalised anxeity disorder"

**Explanation:**

- The documentation records a "Generalised anxeity disorder", which corresponds to the code F41.1 Generalized anxiety disorder [note].

Supported? ☐ yes ☐ partly ☐ no

### 6. I12.0 Hypertensive chronic kidney disease with stage 5 chronic kidney disease or end stage renal disease (hard-00009)

**Note span:** "HTN"

**Explanation:**

- The note only documents hypertension ("HTN") and does not provide any evidence of chronic kidney disease, which is required to assign a code from category I12 according to guideline I.C.9.a.2 [OCG I.C.9.a.2].

**Cited passage OCG I.C.9.a.2: Hypertensive Chronic Kidney Disease (p. 50)**

> Assign codes from category I12, Hypertensive chronic kidney disease, when both hypertension and a condition classifiable to category N18, Chronic kidney disease (CKD), are present. CKD should not be coded as hypertensive if the provider indicates the CKD is not related to the hypertension. The appropriate code from category N18 should be used as a secondary code with a code from category I12 to identify the stage of chronic kidney disease. See Section I.C.14. Chronic kidney disease. If a patient has hypertensive chronic kidney disease and acute renal failure, the acute renal failure should also be coded. Sequence according to the circumstances of the admission/encounter.

Supported? ☐ yes ☐ partly ☐ no

### 7. N18.5 Chronic kidney disease, stage 5 (hard-00009)

**Note span:** "CKD stage 5"

**Explanation:**

- The documentation states "CKD stage 5" indicating chronic kidney disease at stage 5, which corresponds to ICD‑10‑CM code N18.5 as defined for stage 5 CKD in the coding guidelines [note] and [OCG I.C.14.a.1].

**Cited passage OCG I.C.14.a.1: Stages of chronic kidney disease (CKD) (p. 62)**

> The ICD-10-CM classifies CKD based on severity. The severity of CKD is designated by stages 1-5. Stage 2, code N18.2, equates to mild CKD; stage 3, codes N18.30-N18.32, equate to moderate CKD; and stage 4, code N18.4, equates to severe CKD. Code N18.6, End stage renal disease (ESRD), is assigned when the provider has documented end- stage renal disease (ESRD). If both a stage of CKD and ESRD are documented, assign code N18.6 only.

Supported? ☐ yes ☐ partly ☐ no

### 8. J30.9 Allergic rhinitis, unspecified (hard-00010)

**Note span:** "Allergic rhinitis"

**Explanation:**

- The documentation records "Allergic rhinitis", which directly corresponds to the code J30.9 Allergic rhinitis, unspecified [note]

Supported? ☐ yes ☐ partly ☐ no

### 9. K21.9 Gastro-esophageal reflux disease without esophagitis (hard-00010)

**Note span:** "Gastroesophageal reflux disease"

**Explanation:**

- The code K21.9 for gastro‑esophageal reflux disease without esophagitis is appropriate because the documentation states "Gastroesophageal reflux disease" [note].

Supported? ☐ yes ☐ partly ☐ no

### 10. J45.909 Unspecified asthma, uncomplicated (hard-00012)

**Note span:** "Asthama"

**Explanation:**

- The documentation records "Asthama" indicating the patient has asthma, which aligns with J45.909 Unspecified asthma, uncomplicated [note] "Asthama" [OCG I.C.10.a.1].

**Cited passage OCG I.C.10.a.1: Acute exacerbation of chronic obstructive bronchitis and asthma (p. 56)**

> The codes in categories J44 and J45 distinguish between uncomplicated cases and those in acute exacerbation. An acute exacerbation is a worsening or a decompensation of a chronic condition. An acute exacerbation is not equivalent to an infection superimposed on a chronic condition, though an exacerbation may be triggered by an infection.

Supported? ☐ yes ☐ partly ☐ no

