# Evaluation: tuning_rules

- Dataset: `eval/data` (seed 7), 63 files
- Extractor: rules only; 4 background workers
- Processing success rate (valid files): **100.0%**; failure rate 0.0%
- Broken files rejected with an error: 100.0%
- Wall-clock time for the whole set: 71.8 s

## Field accuracy (all files except the 1000-page stress PDF)

122 labelled invoices, 0 not found. Overall field accuracy **99.39%**.

| Field | Accuracy | Misread | Missed | Invented |
|---|---:|---:|---:|---:|
| invoice_number | 99.18% | 1 | 0 | 0 |
| invoice_date | 100.0% | 0 | 0 | 0 |
| supplier_name | 100.0% | 0 | 0 | 0 |
| customer_name | 99.18% | 0 | 1 | 0 |
| subtotal | 99.18% | 1 | 0 | 0 |
| tax | 98.36% | 2 | 0 | 0 |
| total | 99.18% | 0 | 1 | 0 |
| currency | 100.0% | 0 | 0 | 0 |

### By input type

| Input | invoice_number | invoice_date | supplier_name | customer_name | subtotal | tax | total | currency |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| digital | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| form | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| multi | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| photo | 100.0 | 100.0 | 100.0 | 93.3 | 93.3 | 86.7 | 93.3 | 100.0 |
| register | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| scan | 93.8 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |

Line items: 389 of 390 found (recall 99.7%), precision 99.7%.

## Validation

Issue codes: precision 67.0%, recall 100.0%. Review flag: recall 100.0%, precision 81.4%.

| Code | Correct | Raised wrongly | Missed |
|---|---:|---:|---:|
| ambiguous_date | 0 | 13 | 0 |
| cross_check_mismatch | 15 | 0 | 0 |
| duplicate_invoice | 2 | 0 | 0 |
| line_amount_mismatch | 5 | 3 | 0 |
| line_items_mismatch | 5 | 5 | 0 |
| low_confidence | 0 | 8 | 0 |
| missing_field | 33 | 1 | 0 |
| total_mismatch | 7 | 2 | 0 |
| unusual_tax_rate | 0 | 1 | 0 |

## Stress test (one 1000-page PDF)

789 invoices; field accuracy 100.0%; line items 3084/3084.

## Speed (measured by the server)

Time until a file's results are ready (read, extract, validate, save). Building its semantic-search
index happens after that and is shown separately.

| Input | Files | Median s/file | Max s/file | s/page | Median indexing s |
|---|---:|---:|---:|---:|---:|
| digital | 20 | 0.01 | 0.17 | 0.045 | 0.46 |
| form | 1 | 0.02 | 0.02 | 0.009 | 0.93 |
| multi | 1 | 0.03 | 0.03 | 0.001 | 4.66 |
| photo | 15 | 0.89 | 1.41 | 0.92 | 0.35 |
| register | 3 | 0.06 | 0.17 | 0.052 | 5.1 |
| scan | 16 | 1.23 | 1.79 | 1.224 | 0.29 |
| stress | 1 | 1.6 | 1.6 | 0.002 | 50.04 |
