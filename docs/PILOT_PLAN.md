# Silent (shadow-mode) pilot plan (E3), draft

Audience: the client's clinical lead, the coding and pharmacy leads, and the site IT and privacy
officers. The plan needs their sign-off. Open client questions Q1 to Q7 (geography, setting, input
types, licensed databases, hosting) must be answered first, because they change the scope.

## 1. Goal

Measure real-world performance against the section 3 targets before any clinician sees the
system's output, and decide go / no-go for a supervised (visible) pilot.

## 2. Design

| Item | Plan |
|---|---|
| Mode | **Silent.** Documents flow to the system; outputs are stored but not shown to prescribers or pharmacists. Usual care is unchanged. |
| Duration | 8 to 12 weeks, or until 1,000 documents per input type (text, printed scan, handwritten scan) |
| Sites | 1 or 2, chosen to cover the specialties in scope (Q7) |
| Comparator | The pilot's own coders and pharmacists. Their usual-care codes and interventions are collected and compared after the fact. A sample is double-reviewed by an adjudicator. |
| Sampling | All documents, plus a random 5% audit sample of quick-approval outputs (FSD 3.8) |
| Data | Stays on the site's infrastructure. No external LLM calls (Q5). De-identified extracts only for analysis |

## 3. What is measured

- **Accuracy:** ICD top-1 (3-character and full), severe-alert recall, alert precision, NER F1,
  medication attribute F1, OCR CER and calibration (ECE). Each is reported by stratum, with the
  fairness gap, using `python -m src.evaluation.harness`.
- **Safety:** every severe interaction caught by usual care but missed by the system is reviewed
  within 48 hours by the pharmacy lead. Any confirmed miss of a contraindicated combination stops
  the pilot until root-caused.
- **Operations:** P95 latency per input type, queue depth, dead letters and uptime (`/metrics`,
  `/v1/monitoring/alerts`).
- **Routing:** share of quick-approval, mandatory review and hold; drift (PSI, KL) week on week.

## 4. Go / no-go for a visible pilot

All of the following on the pilot data, with 95% confidence intervals reported:

1. Severe-alert recall of 95% or more, and no uncaught contraindicated combination in the curated safety pack.
2. Full-code top-1 of 85% or more and 3-character top-1 of 95% or more, or explicit client acceptance of a lower interim target.
3. Alert precision of 70% or more (definition per Q-E2-1).
4. ECE of 0.05 or less after calibration on non-test data.
5. Fairness gap of 5 points or less for every stratum with at least 30 records.
6. No unresolved high-severity security finding; de-identification validated or replaced.

## 5. Governance

- A weekly review of monitoring alerts and of the misses described above.
- Changes during the pilot (rules, terminology editions, thresholds) are versioned. Metrics are
  reported per version. The locked test set is never used for tuning.
- Stopping rules: a confirmed critical miss (see section 3), a privacy incident, or a sustained
  hold-rate spike that is not explained by input mix.
