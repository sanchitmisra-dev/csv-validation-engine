# Large CSV File Processing & Validation Engine

A reusable, low-memory Python web app and CLI utility that validates large CSV files (**> 500 MB**) using **streaming / chunk processing** and a **temporary disk-backed SQLite database**.

## Verified >500 MB Benchmark (Measured on This Machine)
| Metric | Value |
|---|---|
| Input files | `large_customers.csv` (**5.21 MB**, 100,000 rows) + `large_orders.csv` (**520.0 MB**, 4,542,676 rows) |
| Total data processed | **525.21 MB** (**4,642,676 rows**) |
| Total runtime | **220.75s** (~3 min 41 sec) |
| **Peak RAM (`VmHWM`)** | **`44.8 MB`** *(less than 1/11th of the CSV file size!)* |
| Defects accurately caught | `DuplicateRecord`: 9, `InvalidDataType`: 18, `InvalidDateFormat`: 18, `MissingRelationship`: 1 unique key (`9999999`, 27 affected rows) |

## Features Covered
1. **Streaming / Chunk Processing (>500 MB):** Reads CSV row-by-row with `csv.reader` in **10,000-row chunks**; streams browser uploads to disk in **1 MB chunks**.
2. **Web UI:**
   - Multi-file browser upload **+ Local File Paths mode** (fast for >500 MB demos on the same machine)
   - Mandatory Columns JSON textarea (`{"file.csv": "col1, col2"}`) with live JSON syntax check
   - Key Joins JSON textarea (`{"fk_col, child.csv": "pk_col, parent.csv"}`) **+ Visual Key Join Builder dropdowns**
   - Optional explicit `column_types` JSON override (auto-inferred otherwise)
3. **Mandatory Columns:** Checks missing header columns (`MissingMandatoryColumn`), empty row values (`EmptyMandatoryValue`), and column count mismatches (`ColumnCountMismatch`).
4. **Duplicate Detection:** Normalized SHA-256 row fingerprints stored in temp SQLite (`DuplicateRecord`) + duplicate PK detection on referenced join columns (`DuplicateKey`).
5. **Data Types & Dates:** Supports `integer`, `float`, `boolean`, `date`, `email`, `string`. Auto-infers from first 500 non-empty rows (locks strict type at ≥95% match) and rejects invalid calendar dates like `2025-02-30`.
6. **Key Joins / Referential Integrity:** Flags blank/null FK values (`MissingKeyValue`) and checks foreign keys via SQL `LEFT JOIN ... WHERE target.value IS NULL` (`MissingRelationship`).
7. **Summary Report (JSON):** Preserves the exact PDF sample format (`ErrorType`, `fileName`, `missingReference`) plus row/occurrence metadata and exact counts (error samples capped per file/type so messy huge files don't explode report size).
8. **Low Memory:** Temp SQLite DB uses disk storage with a capped **16 MB** page cache and is automatically deleted when the job finishes.
9. **Sample PK/FK Data:** Included in `sample_data/` (`customers.csv`, `orders.csv`, `order_items.csv`, JSON configs, `sample_output_report.json`, `sample_run.log`) + generator script for >500 MB files.
10. **Application Logs:** Per-job logs (`logs/<job_id>.log`) and `logs/app.log` recording file size, headers, inferred types, row counts, progress every chunk, processing speed, RSS memory MB, and join results.

## Project Structure
```text
csv-validation-engine/
├── app/
│   ├── config.py          # Chunk size, limits, supported date formats
│   ├── type_checks.py     # Pure helper functions for type/date validation & inference
│   ├── logging_setup.py   # Per-job logger + exact Linux RSS/VmHWM memory readers
│   ├── validator.py       # Reusable CSVValidationEngine class + CLI entrypoint
│   ├── main.py            # FastAPI backend (streaming upload, local mode, polling)
│   └── static/            # Single-page UI (index.html, styles.css, app.js)
├── scripts/
│   └── generate_sample_data.py  # Small PK/FK set + --large-mb benchmark generator
├── sample_data/           # Ready-to-demo CSVs, JSON configs, sample report & log
├── tests/
│   └── test_validator.py  # Pytest suite covering every rule + upload API
└── requirements.txt
```

## How to Run

### 1. Web UI
```bash
cd csv-validation-engine
.venv/bin/uvicorn app.main:app --reload
```
Open **http://127.0.0.1:8000** and click **"Load Sample PK/FK Data"** → **"Run Validation"**.  
Swagger docs: **http://127.0.0.1:8000/docs**

### 2. Reusable CLI Mode (Without Web Server)
```bash
.venv/bin/python -m app.validator \
  --files sample_data/customers.csv sample_data/orders.csv sample_data/order_items.csv \
  --mandatory sample_data/mandatory_columns.json \
  --joins sample_data/key_joins.json \
  --types sample_data/column_types.json
```

### 3. Generate >500 MB Benchmark CSVs
```bash
.venv/bin/python scripts/generate_sample_data.py --large-mb 520
```

### 4. Run Tests
```bash
.venv/bin/pytest -v
```

## Quick Logic Summary (For Walkthrough / Review)
1. **Why SQLite instead of Python `set()`?** Even if you read in chunks, storing 5 million row hashes or IDs in a Python `set()` still fills RAM. Storing them in a temp indexed SQLite file on disk kept peak RAM at **`44.8 MB`** for a **`525 MB`** dataset.
2. **How are duplicates caught across chunks?** Each cleaned row (trimmed + lowercased if enabled) is turned into a 32-byte SHA-256 hash. Inside each 10,000-row chunk, we check duplicates locally, then query SQLite in batches of 900 for hashes seen in earlier chunks, and insert only new hashes.
3. **How are missing foreign keys found?** We upsert distinct values + counts for every join column into tiny SQLite tables, then run `SELECT ... FROM child LEFT JOIN parent ON child.value = parent.value WHERE parent.value IS NULL`.
4. **Why `VmHWM` instead of `resource.ru_maxrss`?** On Linux, `ru_maxrss` can inherit the parent process's peak memory across `fork/exec`, whereas `/proc/self/status` (`VmHWM`) reports the exact peak RAM of *this* Python process.
5. **What about typos / fuzzy duplicates?** Normalization (trim + lowercase) handles spaces/casing. Duplicate PK checks catch same ID with altered details, and Key Join checks catch mistyped IDs. Full fuzzy text matching (`O(n²)`) is intentionally kept out of scope for >500 MB streaming.
