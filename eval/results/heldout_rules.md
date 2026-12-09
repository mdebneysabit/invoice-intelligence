# Evaluation: heldout_rules

- Dataset: `eval/data_heldout` (seed 2027), 63 files
- Extractor: rules only; 4 background workers
- Processing success rate (valid files): **100.0%**; failure rate 0.0%
- Broken files rejected with an error: 100.0%
- Wall-clock time for the whole set: 68.7 s

## Field accuracy (all files except the 1000-page stress PDF)

122 labelled invoices, 0 not found. Overall field accuracy **99.59%**.

| Field | Accuracy | Misread | Missed | Invented |
|---|---:|---:|---:|---:|
| invoice_number | 98.36% | 2 | 0 | 0 |
| invoice_date | 100.0% | 0 | 0 | 0 |
| supplier_name | 100.0% | 0 | 0 | 0 |
| customer_name | 100.0% | 0 | 0 | 0 |
| subtotal | 99.18% | 1 | 0 | 0 |
| tax | 99.18% | 1 | 0 | 0 |
| total | 100.0% | 0 | 0 | 0 |
| currency | 100.0% | 0 | 0 | 0 |

### By input type

| Input | invoice_number | invoice_date | supplier_name | customer_name | subtotal | tax | total | currency |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| digital | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| form | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| multi | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| photo | 100.0 | 100.0 | 100.0 | 100.0 | 93.3 | 93.3 | 100.0 | 100.0 |
| register | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |
| scan | 87.5 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 | 100.0 |

Line items: 406 of 406 found (recall 100.0%), precision 100.0%.

## Validation

Issue codes: precision 67.0%, recall 100.0%. Review flag: recall 100.0%, precision 88.2%.

| Code | Correct | Raised wrongly | Missed |
|---|---:|---:|---:|
| ambiguous_date | 0 | 15 | 0 |
| cross_check_mismatch | 6 | 0 | 0 |
| duplicate_invoice | 2 | 0 | 0 |
| line_amount_mismatch | 9 | 3 | 0 |
| line_items_mismatch | 9 | 4 | 0 |
| low_confidence | 0 | 10 | 0 |
| missing_field | 44 | 0 | 0 |
| tax_exceeds_subtotal | 0 | 1 | 0 |
| total_mismatch | 3 | 2 | 0 |
| unusual_tax_rate | 0 | 1 | 0 |

## Stress test (one 1000-page PDF)

766 invoices; field accuracy 100.0%; line items 3121/3121.

## Speed (measured by the server)

Time until a file's results are ready (read, extract, validate, save). Building its semantic-search
index happens after that and is shown separately.

| Input | Files | Median s/file | Max s/file | s/page | Median indexing s |
|---|---:|---:|---:|---:|---:|
| digital | 20 | 0.01 | 0.16 | 0.042 | 0.44 |
| form | 1 | 0.02 | 0.02 | 0.009 | 1.27 |
| multi | 1 | 0.08 | 0.08 | 0.003 | 5.51 |
| photo | 15 | 0.97 | 1.31 | 0.993 | 0.29 |
| register | 3 | 0.07 | 0.22 | 0.069 | 5.08 |
| scan | 16 | 1.17 | 1.89 | 1.208 | 0.41 |
| stress | 1 | 1.66 | 1.66 | 0.002 | 46.88 |
