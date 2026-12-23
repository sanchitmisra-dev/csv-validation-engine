# Plan: Large CSV File Processing & Validation Engine

**Stack:** Python 3.12, FastAPI, `csv` module, SQLite (temp DB per job), Vanilla HTML/CSS/JS

---

## 1. Feature Checklist

| # | Requirement | Planned Solution |
|---|---|---|
| 1 & 8 | Read CSVs **> 500 MB** using streaming/chunks without loading into RAM | Stream uploads in 1 MB chunks to disk + parse with Python `csv.reader` in **10,000-row batches** + store row hashes & join keys in a **temp SQLite DB** (not Python `dict`/`set`) |
| 2.i | UI to select multiple CSV files | Browser multi-file upload **+ optional local file paths** mode (fast for demoing >500 MB files on the same machine) |
| 2.ii | JSON input for mandatory columns per file (`{"a.csv": "col1, col2"}`) | Textarea accepting exact PDF JSON format, with live JSON validation |
| 2.iii | Select **or** enter Key Joins (`{"col1, a.csv": "col2, b.csv"}`) | Visual join builder (dropdowns) **synced with** editable JSON textarea |
| 3 | Validate mandatory columns | Check header contains them (`MissingMandatoryColumn`), every row has non-empty values (`EmptyMandatoryValue`), and row column count matches header (`ColumnCountMismatch`) |
| 4 | Identify duplicate records | Canonical SHA-256 row hash checked against SQLite temp table in 10k-row batches (`DuplicateRecord`) + duplicate PK check on referenced join keys (`DuplicateKey`) |
| 5 | Validate data types & dates | Auto-infer column types from first 500 non-empty rows (strict types like `int`, `float`, `date`, `boolean`, `email` locked only when ≥95% match) **+ optional explicit `column_types` JSON override** |
| 6 | Identify missing & invalid values wrt Key Joins | Collect distinct values + counts in SQLite per join column; run `LEFT JOIN ... WHERE target IS NULL` in SQLite; flag blank/null FKs separately (`MissingKeyValue`) |
| 7 | Summary report matching sample JSON | Save `reports/<job_id>_report.json` preserving exact PDF keys (`ErrorType`, `fileName`, `missingReference`) + metadata (`rowNumber`, `column`, `value`, `occurrences`) and exact totals (cap error samples at 200 per error type per file) |
| 9 | Sample PK/FK CSV files | Script generating small sample set (`customers.csv`, `orders.csv`, `order_items.csv` with intentional bugs) **+ flag to generate >500 MB benchmark CSVs** |
| 10 | Application logs | Per-job log (`logs/<job_id>.log`) + `logs/app.log`: input row count, rows processed, progress every chunk, RSS memory, inferred types, debug info, errors |
| Deliverable | Reusable utility | Keep `CSVValidationEngine` independent of FastAPI so it works via **UI**, **REST API**, **CLI**, or **Python import** |

---

## 2. Data Flow

```text
Browser / CLI
   │  (stream upload in 1 MB chunks, or pass local file paths)
   ▼
FastAPI (background thread → returns job_id immediately)
   │
   ▼
CSVValidationEngine (chunk_size = 10,000 rows)
   ├── Stream file row-by-row with csv.reader
   ├── Validate headers, column counts, mandatory values, types/dates
   ├── Batch-check & insert row hashes into temp SQLite DB  ──► DuplicateRecord
   ├── Batch-upsert distinct join-column values into SQLite
   └── Run SQL LEFT JOIN ... WHERE target.value IS NULL     ──► MissingRelationship
   │
   ▼
Outputs: reports/<job_id>_report.json  +  logs/<job_id>.log  (temp SQLite deleted in finally block)
```

---

## 3. Proposed File Structure

```text
csv-validation-engine/
├── PLAN.md
├── app/
│   ├── __init__.py
│   ├── config.py          # Constants (paths, chunk size, sample cap, date formats)
│   ├── type_checks.py     # Pure helpers: is_int, is_float, is_date, is_bool, is_email, infer_type
│   ├── logging_setup.py   # Per-job + app logger + RSS memory helper
│   ├── validator.py       # Reusable CSVValidationEngine class + CLI entrypoint
│   ├── main.py            # FastAPI routes (upload, local-path run, job poll, report, log, download)
│   └── static/index.html  # Clean single-page UI (HTML/CSS/vanilla JS, no build step)
├── scripts/
│   └── generate_sample_data.py  # Small PK/FK set + optional >500 MB generator
├── sample_data/           # Small CSVs + sample JSON configs ready to demo
├── tests/
│   └── test_validator.py  # Automated tests covering every rule + edge cases
├── requirements.txt
└── README.md
```

---

## 4. Build Order (Step-by-Step)

- [x] Step 1: `config.py` + `type_checks.py` + `logging_setup.py`
- [x] Step 2: `validator.py` (core streaming + SQLite engine)
- [x] Step 3: `scripts/generate_sample_data.py` + `tests/test_validator.py`
- [x] Step 4: `main.py` + `static/index.html` (FastAPI + single-page UI)
- [x] Step 5: Real >500 MB benchmark (measured runtime + peak RAM)
- [ ] Step 6: Full walkthrough + mock code-review / viva

---

## 5. Decisions Log

- Upload mode + local-path mode: **Both implemented**
- Duplicate check: **Whole-row SHA-256 (trim + lowercase toggle) + Duplicate PK check on target join columns**
- Type inference: **Auto-infer (first 500 rows, ≥95% match) + optional explicit override**
- Error sample cap: **200 per error type per file (exact counts always preserved)**
