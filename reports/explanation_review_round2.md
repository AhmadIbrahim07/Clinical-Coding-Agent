# Explanation review (openai/gpt-oss-120b, synthetic_dev, next 50 coded diagnoses, excluding the 32 records of reports/explanation_eval.json)

> A valid citation does not mean the cited passage supports the sentence: the validator checks that section ids were provided and that quotes are exact substrings of the note, not entailment. Support must be judged by a human (see the side-by-side review).

| Metric | Value |
|---|---|
| diagnoses | 50 |
| explanations_produced_pct | 86.0 |
| rejected_pct | 14.0 |
| unavailable | 0 |
| sentences_total | 50 |
| sentences_valid_citation_pct | 88.0 |
| drop reasons | {'quote_not_in_note': 4, 'uncited': 1, 'other_code': 1} |
| LLM usage | 42 calls, 8 cache hits, 37707 + 5137 tokens |

## 10 explanations side by side with the cited passages (manual support review)

### 1. L93.0 Discoid lupus erythematosus (hard-00037)

**Note span:** "Discoid lupus erythematosus"

**Explanation:**

- The assigned code L93.0 corresponds to Discoid lupus erythematosus as documented in the note "Discoid lupus erythematosus". [note]

Supported? ☐ yes ☐ partly ☐ no

### 2. J02.9 Acute pharyngitis, unspecified (hard-00038)

**Note span:** "Acute pharyngitus"

**Explanation:**

- The code J02.9 Acute pharyngitis, unspecified is appropriate because the documentation states an "Acute pharyngitus" indicating an acute inflammation of the pharynx without a more specific etiology, thus an unspecified code is required [note] [OCG I.A.9.b].

**Cited passage OCG I.A.9.b: “Unspecified” codes (p. 9)**

> Codes titled “unspecified” are for use when the information in the medical record is insufficient to assign a more specific code. For those categories for which an unspecified code is not provided, the “other specified” code may represent both other and unspecified. See Section I.B.18. Use of Signs/Symptom/Unspecified Codes

Supported? ☐ yes ☐ partly ☐ no

### 3. I25.10 Atherosclerotic heart disease of native coronary artery without angina pectoris (hard-00038)

**Note span:** "CAD"

**Explanation:**

- The documentation records "CAD", indicating coronary artery disease, which aligns with I25.10 Atherosclerotic heart disease of native coronary artery without angina pectoris [note] [OCG I.C.9.b].

**Cited passage OCG I.C.9.b: Atherosclerotic Coronary Artery Disease and Angina (p. 52)**

> ICD-10-CM has combination codes for atherosclerotic heart disease with angina pectoris. The subcategories for these codes are I25.11, Atherosclerotic heart disease of native coronary artery with angina pectoris and I25.7, Atherosclerosis of coronary artery bypass graft(s) and coronary artery of transplanted heart with angina pectoris. When using one of these combination codes it is not necessary to use an additional code for angina pectoris. A causal relationship can be assumed in a patient with both atherosclerosis and angina pectoris, unless the documentation indicates the angina is due to something other than the atherosclerosis. If a patient with coronary artery disease is admitted due to an acute myocardial infarction (AMI), the AMI should be sequenced before the coronary artery disease. See Section I.C.9. Acute myocardial infarction (AMI)

Supported? ☐ yes ☐ partly ☐ no

### 4. R20.2 Paresthesia of skin (hard-00039)

**Note span:** "pins"

**Explanation:**

- The note records the patient feeling "pins", a sensory disturbance consistent with paresthesia of skin [note] [OCG IV.D].

**Cited passage OCG IV.D: Codes that describe symptoms and signs (p. 113)**

> Codes that describe symptoms and signs, as opposed to diagnoses, are acceptable for reporting purposes when a diagnosis has not been established (confirmed) by the provider. Chapter 18 of ICD-10-CM, Symptoms, Signs, and Abnormal Clinical and Laboratory Findings Not Elsewhere Classified (codes R00-R99) contain many, but not all codes for symptoms.

Supported? ☐ yes ☐ partly ☐ no

### 5. R20.2 Paresthesia of skin (hard-00039)

**Note span:** "needles in hands"

**Explanation:**

- The documentation reports a sensation of "needles in hands", which corresponds to a paresthesia of the skin [note] and symptom coding is appropriate when a diagnosis has not been established [OCG IV.D].

**Cited passage OCG IV.D: Codes that describe symptoms and signs (p. 113)**

> Codes that describe symptoms and signs, as opposed to diagnoses, are acceptable for reporting purposes when a diagnosis has not been established (confirmed) by the provider. Chapter 18 of ICD-10-CM, Symptoms, Signs, and Abnormal Clinical and Laboratory Findings Not Elsewhere Classified (codes R00-R99) contain many, but not all codes for symptoms.

Supported? ☐ yes ☐ partly ☐ no

### 6. I73.00 Raynaud's syndrome without gangrene (hard-00039)

**Note span:** "Raynaud's phenomenon"

**Explanation:**

- The assigned code I73.00 Raynaud's syndrome without gangrene matches the documentation because the note explicitly states "Raynaud's phenomenon" indicating the presence of Raynaud's syndrome.[note]

Supported? ☐ yes ☐ partly ☐ no

### 7. K21.9 Gastro-esophageal reflux disease without esophagitis (hard-00041)

**Note span:** "Gastroesophagel reflux disease"

**Explanation:**

- The assigned code K21.9 corresponds to gastro‑esophageal reflux disease without esophagitis, which matches the documentation stating "Gastroesophagel reflux disease" [note].

Supported? ☐ yes ☐ partly ☐ no

### 8. F41.1 Generalized anxiety disorder (hard-00041)

**Note span:** "GAD"

**Explanation:**

- The code F41.1 Generalized anxiety disorder is appropriate because the documentation states "GAD" indicating generalized anxiety disorder.[note]

Supported? ☐ yes ☐ partly ☐ no

### 9. N28.89 Other specified disorders of kidney and ureter (hard-00041)

**Note span:** "kidneys failing"

**Explanation:**

- The documentation states the patient has "kidneys failing", which aligns with a disorder of the kidney that is not otherwise classified, supporting the assignment of N28.89 Other specified disorders of kidney and ureter. [note]

Supported? ☐ yes ☐ partly ☐ no

### 10. J02.9 Acute pharyngitis, unspecified (hard-00042)

**Note span:** "Acute pharyngitis"

**Explanation:**

- The documentation states "Acute pharyngitis" which matches the code title Acute pharyngitis, unspecified [note] and the code is appropriate because the record does not provide a more specific etiology, so an unspecified code is indicated [OCG I.A.9.b].

**Cited passage OCG I.A.9.b: “Unspecified” codes (p. 9)**

> Codes titled “unspecified” are for use when the information in the medical record is insufficient to assign a more specific code. For those categories for which an unspecified code is not provided, the “other specified” code may represent both other and unspecified. See Section I.B.18. Use of Signs/Symptom/Unspecified Codes

Supported? ☐ yes ☐ partly ☐ no

