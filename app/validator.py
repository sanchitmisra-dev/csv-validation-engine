"""
Reusable streaming CSV Processing & Validation Engine.

How memory stays flat even on >500 MB CSV files:
1. Reads each CSV row-by-row with Python's built-in csv.reader (never loads whole file).
2. Groups rows into chunks (default: 10,000 rows) and clears each chunk after processing.
3. Stores row fingerprints (SHA-256) and join keys inside a temporary SQLite database
   on disk (NOT in Python sets/dicts) with a capped 16 MB page cache.
4. Checks foreign-key joins using SQL LEFT JOIN ... WHERE target.value IS NULL.
5. Caps stored sample errors per (file, ErrorType) while keeping exact total counts.

Works standalone (Python import / CLI) OR called from FastAPI.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import tempfile
import time
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from app.config import (
    DEFAULT_CHUNK_ROWS,
    MAX_ERROR_SAMPLES_PER_GROUP,
    RELATIONSHIP_MATCH_THRESHOLD,
    REPORTS_DIR,
    SUPPORTED_TYPES,
    TYPE_SAMPLE_ROWS,
)
from app.logging_setup import create_job_logger, get_memory_mb, get_peak_memory_mb
from app.type_checks import infer_column_type, is_valid_value


def parse_mandatory_columns(raw: Optional[dict[str, str]]) -> dict[str, list[str]]:
    """
    Convert PDF JSON format:
        {"orders.csv": "order_id, customer_id"}
    into:
        {"orders.csv": ["order_id", "customer_id"]}
    """
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Mandatory columns must be a JSON object mapping filename -> comma-separated columns.")

    parsed: dict[str, list[str]] = {}
    for filename, cols_str in raw.items():
        clean_name = str(filename).strip()
        if not clean_name:
            continue
        if isinstance(cols_str, list):
            cols = [str(c).strip() for c in cols_str if str(c).strip()]
        elif isinstance(cols_str, str):
            cols = [c.strip() for c in cols_str.split(",") if c.strip()]
        else:
            raise ValueError(f"Mandatory columns for '{clean_name}' must be a comma-separated string.")
        parsed[clean_name] = cols
    return parsed


def _split_col_file(expr: str) -> tuple[str, str]:
    """Parse 'ColumnName, FileName.csv' into ('ColumnName', 'FileName.csv')."""
    if not isinstance(expr, str) or "," not in expr:
        raise ValueError(f"Invalid join expression '{expr}'. Expected format: 'ColumnName, FileName.csv'.")
    col, filename = expr.split(",", 1)
    col, filename = col.strip(), filename.strip()
    if not col or not filename:
        raise ValueError(f"Invalid join expression '{expr}'. Both column and filename are required.")
    return col, filename


def parse_key_joins(raw: Optional[dict[str, str]]) -> list[dict[str, str]]:
    """
    Convert PDF JSON format:
        {"customer_id, orders.csv": "customer_id, customers.csv"}
    into a clean list of join rule dicts.
    """
    if not raw:
        return []
    if not isinstance(raw, dict):
        raise ValueError("Key joins must be a JSON object mapping 'col, source.csv' -> 'col, target.csv'.")

    joins = []
    for src_expr, tgt_expr in raw.items():
        src_col, src_file = _split_col_file(src_expr)
        tgt_col, tgt_file = _split_col_file(tgt_expr)
        joins.append(
            {
                "sourceFile": src_file,
                "sourceColumn": src_col,
                "targetFile": tgt_file,
                "targetColumn": tgt_col,
            }
        )
    return joins


def parse_primary_keys(raw: Optional[dict[str, str]]) -> dict[str, list[str]]:
    """
    Convert optional Primary Keys JSON:
        {"orders.csv": "order_id"}  or  {"a.csv": "col1, col2"}
    into:
        {"orders.csv": ["order_id"]}
    """
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Primary keys must be a JSON object mapping filename -> column name(s).")
    return parse_mandatory_columns(raw)


def parse_column_types(raw: Optional[dict[str, dict[str, str]]]) -> dict[str, dict[str, str]]:
    """Validate optional explicit column types override."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Column types must be a JSON object mapping filename -> {column: type}.")

    parsed: dict[str, dict[str, str]] = {}
    for filename, col_map in raw.items():
        if not isinstance(col_map, dict):
            raise ValueError(f"Column types for '{filename}' must be an object of {{column: type}}.")
        clean_map = {}
        for col, dtype in col_map.items():
            clean_type = str(dtype).strip().lower()
            if clean_type not in SUPPORTED_TYPES:
                raise ValueError(
                    f"Unsupported type '{dtype}' for {filename}.{col}. Allowed: {', '.join(SUPPORTED_TYPES)}."
                )
            clean_map[str(col).strip()] = clean_type
        parsed[str(filename).strip()] = clean_map
    return parsed


def compute_row_hash(row: list[str], case_insensitive: bool = True) -> bytes:
    """
    Turn one CSV row into a fixed 32-byte SHA-256 fingerprint.
    Normalizing spaces/casing catches duplicates like 'Rahul ' vs 'rahul'.
    Using JSON serialization prevents boundary collisions like ['a,b', 'c'] vs ['a', 'b,c'].
    """
    if case_insensitive:
        normalized = [cell.strip().lower() for cell in row]
    else:
        normalized = [cell.strip() for cell in row]
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).digest()


class ErrorCollector:
    """Tracks exact error counts while capping stored sample entries per (file, ErrorType)."""

    def __init__(self, max_per_group: int = MAX_ERROR_SAMPLES_PER_GROUP):
        self.max_per_group = max_per_group
        self.counts_by_type: dict[str, int] = defaultdict(int)
        self.counts_by_file: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.samples: list[dict] = []
        self.truncated = False

    def add(self, error_type: str, file_name: str, extra: dict) -> None:
        self.counts_by_type[error_type] += 1
        self.counts_by_file[file_name][error_type] += 1

        if self.counts_by_file[file_name][error_type] <= self.max_per_group:
            entry = {"ErrorType": error_type, "fileName": file_name}
            entry.update(extra)
            self.samples.append(entry)
        else:
            self.truncated = True


class CSVValidationEngine:
    """Main streaming CSV validation engine."""

    def __init__(
        self,
        chunk_rows: int = DEFAULT_CHUNK_ROWS,
        case_insensitive_duplicates: bool = True,
        max_error_samples: int = MAX_ERROR_SAMPLES_PER_GROUP,
        relationship_match_threshold: float = RELATIONSHIP_MATCH_THRESHOLD,
    ):
        self.chunk_rows = chunk_rows
        self.case_insensitive_duplicates = case_insensitive_duplicates
        self.max_error_samples = max_error_samples
        self.relationship_match_threshold = relationship_match_threshold

    def _open_temp_db(self, db_path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(db_path))
        # Fast temp settings + capped 16 MB page cache so SQLite doesn't eat RAM.
        conn.execute("PRAGMA journal_mode = OFF;")
        conn.execute("PRAGMA synchronous = OFF;")
        conn.execute("PRAGMA temp_store = FILE;")
        conn.execute("PRAGMA cache_size = -16000;")
        conn.execute(
            """
            CREATE TABLE row_hashes (
                file_idx  INTEGER NOT NULL,
                row_hash  BLOB NOT NULL,
                first_row INTEGER NOT NULL,
                PRIMARY KEY (file_idx, row_hash)
            )
            """
        )
        return conn

    def _table_for_join_col(
        self,
        conn: sqlite3.Connection,
        table_map: dict[tuple[str, str], str],
        filename: str,
        column: str,
    ) -> str:
        key = (filename, column)
        if key not in table_map:
            table_name = f"jk_{len(table_map)}"
            conn.execute(
                f"""
                CREATE TABLE {table_name} (
                    value       TEXT PRIMARY KEY,
                    first_row   INTEGER NOT NULL,
                    occurrences INTEGER NOT NULL
                )
                """
            )
            table_map[key] = table_name
        return table_map[key]

    def _flush_duplicates(
        self,
        conn: sqlite3.Connection,
        file_idx: int,
        filename: str,
        chunk_hashes: list[tuple[int, bytes]],
        errors: ErrorCollector,
    ) -> int:
        """
        Check a chunk of (row_number, hash) pairs against SQLite.
        1. Catch duplicates inside the same chunk using a small dict.
        2. Query SQLite in batches of 900 for hashes seen in earlier chunks.
        3. Insert only the newly seen hashes into SQLite.
        """
        dup_count = 0
        unique_in_chunk: dict[bytes, int] = {}

        for row_num, digest in chunk_hashes:
            if digest in unique_in_chunk:
                dup_count += 1
                errors.add(
                    "DuplicateRecord",
                    filename,
                    {
                        "rowNumber": row_num,
                        "duplicateOfRow": unique_in_chunk[digest],
                        "message": f"Row {row_num} is a duplicate of row {unique_in_chunk[digest]}",
                    },
                )
            else:
                unique_in_chunk[digest] = row_num

        # Query SQLite for hashes already seen in earlier chunks (SQLite max vars ~999).
        existing: dict[bytes, int] = {}
        all_digests = list(unique_in_chunk.keys())
        for start in range(0, len(all_digests), 900):
            batch = all_digests[start : start + 900]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT row_hash, first_row
                FROM row_hashes
                WHERE file_idx = ? AND row_hash IN ({placeholders})
                """,
                [file_idx] + batch,
            ).fetchall()
            for digest, first_row in rows:
                existing[digest] = first_row

        new_rows = []
        for digest, row_num in unique_in_chunk.items():
            if digest in existing:
                dup_count += 1
                errors.add(
                    "DuplicateRecord",
                    filename,
                    {
                        "rowNumber": row_num,
                        "duplicateOfRow": existing[digest],
                        "message": f"Row {row_num} is a duplicate of row {existing[digest]}",
                    },
                )
            else:
                new_rows.append((file_idx, digest, row_num))

        if new_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO row_hashes (file_idx, row_hash, first_row) VALUES (?, ?, ?)",
                new_rows,
            )

        return dup_count

    def _flush_join_values(
        self,
        conn: sqlite3.Connection,
        table_name: str,
        value_buffer: dict[str, tuple[int, int]],
    ) -> None:
        """Upsert distinct join-column values and occurrence counts into SQLite."""
        if not value_buffer:
            return
        rows = [(val, first_row, count) for val, (first_row, count) in value_buffer.items()]
        conn.executemany(
            f"""
            INSERT INTO {table_name} (value, first_row, occurrences)
            VALUES (?, ?, ?)
            ON CONFLICT(value) DO UPDATE SET occurrences = occurrences + excluded.occurrences
            """,
            rows,
        )
        value_buffer.clear()

    def _validate_single_file(
        self,
        conn: sqlite3.Connection,
        file_idx: int,
        file_path: Path,
        filename: str,
        mandatory_cols: list[str],
        explicit_types: dict[str, str],
        join_cols_to_track: dict[str, str],  # {col_name: sqlite_table_name}
        errors: ErrorCollector,
        logger,
        progress_cb: Optional[Callable[[dict], None]],
    ) -> dict:
        """Stream one CSV file, run row-level validations, and populate SQLite tables."""
        file_size_mb = round(file_path.stat().st_size / (1024 * 1024), 2)
        start_time = time.perf_counter()
        logger.info(f"--- Processing file '{filename}' ({file_size_mb} MB) ---")

        summary = {
            "fileName": filename,
            "fileSizeMB": file_size_mb,
            "columns": [],
            "columnCount": 0,
            "totalDataRows": 0,
            "rowsProcessed": 0,
            "duplicateRows": 0,
            "emptyMandatoryValues": 0,
            "invalidTypeValues": 0,
            "invalidDateValues": 0,
            "columnCountMismatches": 0,
            "missingKeyValues": 0,
            "missingMandatoryColumns": [],
            "columnTypes": {},
            "durationSeconds": 0.0,
        }

        with open(file_path, "r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            raw_header = next(reader, None)
            if not raw_header:
                errors.add("EmptyFile", filename, {"message": f"File '{filename}' is empty or missing a header row."})
                logger.warning(f"File '{filename}' has no header row.")
                return summary

            headers = [h.strip() for h in raw_header]
            header_index = {name: idx for idx, name in enumerate(headers)}
            summary["columns"] = headers
            summary["columnCount"] = len(headers)
            logger.debug(f"[{filename}] Header ({len(headers)} cols): {headers}")

            # 1. Check mandatory columns exist in header.
            mandatory_indices: list[tuple[str, int]] = []
            for col in mandatory_cols:
                if col not in header_index:
                    summary["missingMandatoryColumns"].append(col)
                    errors.add(
                        "MissingMandatoryColumn",
                        filename,
                        {"column": col, "message": f"Mandatory column '{col}' missing in header of '{filename}'."},
                    )
                    logger.warning(f"[{filename}] Missing mandatory column '{col}'.")
                else:
                    mandatory_indices.append((col, header_index[col]))

            join_indices = [
                (col, header_index[col], table_name)
                for col, table_name in join_cols_to_track.items()
                if col in header_index
            ]

            # Buffers hold AT MOST TYPE_SAMPLE_ROWS (for inference) or chunk_rows (for SQLite batching).
            sample_rows_buffer: list[tuple[int, list[str]]] = []
            sample_col_values: list[list[str]] = [[] for _ in headers]
            resolved_types: dict[int, str] = {}
            types_ready = False

            chunk_hashes: list[tuple[int, bytes]] = []
            join_buffers: dict[str, dict[str, tuple[int, int]]] = {
                table_name: {} for _, _, table_name in join_indices
            }

            def finalize_types() -> None:
                nonlocal types_ready
                for idx, col_name in enumerate(headers):
                    if col_name in explicit_types:
                        resolved_types[idx] = explicit_types[col_name]
                    else:
                        resolved_types[idx] = infer_column_type(sample_col_values[idx])
                    summary["columnTypes"][col_name] = resolved_types[idx]
                types_ready = True
                logger.info(f"[{filename}] Column types: {summary['columnTypes']}")
                sample_col_values.clear()

            def validate_types_for_row(row_num: int, row: list[str]) -> None:
                for idx, col_name in enumerate(headers):
                    if idx >= len(row):
                        continue
                    val = row[idx].strip()
                    if not val:
                        continue
                    expected = resolved_types[idx]
                    if expected == "string":
                        continue
                    if not is_valid_value(val, expected):
                        if expected == "date":
                            summary["invalidDateValues"] += 1
                            errors.add(
                                "InvalidDateFormat",
                                filename,
                                {
                                    "rowNumber": row_num,
                                    "column": col_name,
                                    "value": val,
                                    "expectedType": "date",
                                    "message": f"Invalid date '{val}' in column '{col_name}' (row {row_num}).",
                                },
                            )
                        else:
                            summary["invalidTypeValues"] += 1
                            errors.add(
                                "InvalidDataType",
                                filename,
                                {
                                    "rowNumber": row_num,
                                    "column": col_name,
                                    "value": val,
                                    "expectedType": expected,
                                    "message": f"Value '{val}' in '{col_name}' is not a valid {expected} (row {row_num}).",
                                },
                            )

            # Track join-column values (flag blanks separately, and skip malformed
            # values like 'ABC' in an integer join key so they aren't double-reported
            # as MissingRelationship after InvalidDataType).
            def record_join_values(cur_row_num: int, cur_row: list[str]) -> None:
                for col_name, col_idx, table_name in join_indices:
                    val = cur_row[col_idx].strip() if col_idx < len(cur_row) else ""
                    if not val:
                        summary["missingKeyValues"] += 1
                        errors.add(
                            "MissingKeyValue",
                            filename,
                            {
                                "rowNumber": cur_row_num,
                                "column": col_name,
                                "message": f"Blank/missing join key value in '{col_name}' at row {cur_row_num}.",
                            },
                        )
                        continue
                    expected = resolved_types.get(col_idx, "string")
                    if expected != "string" and not is_valid_value(val, expected):
                        continue
                    buf = join_buffers[table_name]
                    if val in buf:
                        first_seen, occ = buf[val]
                        buf[val] = (first_seen, occ + 1)
                    else:
                        buf[val] = (cur_row_num, 1)

            def flush_chunk(total_rows_now: int) -> None:
                if chunk_hashes:
                    summary["duplicateRows"] += self._flush_duplicates(
                        conn, file_idx, filename, chunk_hashes, errors
                    )
                    chunk_hashes.clear()
                for table_name, buf in join_buffers.items():
                    self._flush_join_values(conn, table_name, buf)
                conn.commit()

                elapsed = max(time.perf_counter() - start_time, 0.001)
                mem = get_memory_mb()
                logger.debug(
                    f"[{filename}] Processed {total_rows_now:,} rows "
                    f"({total_rows_now / elapsed:,.0f} rows/sec) | RSS RAM: {mem} MB"
                )
                if progress_cb:
                    progress_cb(
                        {
                            "currentFile": filename,
                            "currentFileRows": total_rows_now,
                            "memoryMB": mem,
                        }
                    )

            row_num = 1  # Row 1 is the header; data rows start at 2.
            data_rows = 0
            for row in reader:
                row_num += 1
                data_rows += 1

                # 2. Check row column count matches header.
                if len(row) != len(headers):
                    summary["columnCountMismatches"] += 1
                    errors.add(
                        "ColumnCountMismatch",
                        filename,
                        {
                            "rowNumber": row_num,
                            "expectedColumns": len(headers),
                            "actualColumns": len(row),
                            "message": f"Row {row_num} has {len(row)} columns, expected {len(headers)}.",
                        },
                    )

                # 3. Check mandatory columns are non-empty.
                for col_name, col_idx in mandatory_indices:
                    val = row[col_idx].strip() if col_idx < len(row) else ""
                    if not val:
                        summary["emptyMandatoryValues"] += 1
                        errors.add(
                            "EmptyMandatoryValue",
                            filename,
                            {
                                "rowNumber": row_num,
                                "column": col_name,
                                "message": f"Mandatory column '{col_name}' is empty at row {row_num}.",
                            },
                        )

                # 4 & 5. Data type / date validation + join-key tracking.
                # Infer types from first 500 rows, then validate & record join keys cleanly.
                if not types_ready:
                    sample_rows_buffer.append((row_num, row))
                    for idx in range(min(len(row), len(headers))):
                        val = row[idx].strip()
                        if val:
                            sample_col_values[idx].append(val)
                    if data_rows >= TYPE_SAMPLE_ROWS:
                        finalize_types()
                        for s_row_num, s_row in sample_rows_buffer:
                            validate_types_for_row(s_row_num, s_row)
                            record_join_values(s_row_num, s_row)
                        sample_rows_buffer.clear()
                else:
                    validate_types_for_row(row_num, row)
                    record_join_values(row_num, row)

                # 6. Collect row hash for chunked duplicate check.
                chunk_hashes.append((row_num, compute_row_hash(row, self.case_insensitive_duplicates)))

                if len(chunk_hashes) >= self.chunk_rows:
                    flush_chunk(data_rows)

            # Finish any short file (< TYPE_SAMPLE_ROWS rows).
            if not types_ready:
                finalize_types()
                for s_row_num, s_row in sample_rows_buffer:
                    validate_types_for_row(s_row_num, s_row)
                    record_join_values(s_row_num, s_row)
                sample_rows_buffer.clear()

            # Flush remaining rows in the last partial chunk.
            flush_chunk(data_rows)

        duration = round(time.perf_counter() - start_time, 3)
        summary["totalDataRows"] = data_rows
        summary["rowsProcessed"] = data_rows
        summary["durationSeconds"] = duration

        logger.info(
            f"Completed '{filename}': input_rows={data_rows:,}, processed={data_rows:,}, "
            f"duplicates={summary['duplicateRows']:,}, empty_mandatory={summary['emptyMandatoryValues']:,}, "
            f"invalid_types={summary['invalidTypeValues']:,}, invalid_dates={summary['invalidDateValues']:,}, "
            f"missing_keys={summary['missingKeyValues']:,}, duration={duration}s, RSS={get_memory_mb()} MB"
        )
        return summary

    def validate(
        self,
        files: dict[str, Path],
        mandatory_columns: Optional[dict[str, str]] = None,
        key_joins: Optional[dict[str, str]] = None,
        primary_keys: Optional[dict[str, str]] = None,
        column_types: Optional[dict[str, dict[str, str]]] = None,
        job_id: Optional[str] = None,
        progress_cb: Optional[Callable[[dict], None]] = None,
    ) -> tuple[dict, Path, Path]:
        """
        Validate multiple CSV files end-to-end.
        Returns: (report_dict, report_json_path, log_file_path)
        """
        job_id = job_id or f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        logger, log_path = create_job_logger(job_id)
        started_at = datetime.now().isoformat(timespec="seconds")
        wall_start = time.perf_counter()

        mandatory_map = parse_mandatory_columns(mandatory_columns)
        joins = parse_key_joins(key_joins)
        primary_keys_map = parse_primary_keys(primary_keys)
        types_map = parse_column_types(column_types)

        logger.info(f"Starting validation job '{job_id}' with {len(files)} file(s): {list(files.keys())}")
        logger.info(
            f"Chunk size: {self.chunk_rows:,} rows | Case-insensitive dupes: {self.case_insensitive_duplicates} | "
            f"Relationship threshold: {self.relationship_match_threshold}%"
        )
        logger.debug(f"Mandatory columns config: {mandatory_map}")
        logger.debug(f"Key joins config: {joins}")
        logger.debug(f"Primary keys config: {primary_keys_map}")
        logger.debug(f"Explicit column types: {types_map}")

        errors = ErrorCollector(max_per_group=self.max_error_samples)
        file_summaries: list[dict] = []
        join_summaries: list[dict] = []

        # Validate join and primary-key filenames up front.
        for join in joins:
            for key in ("sourceFile", "targetFile"):
                if join[key] not in files:
                    raise ValueError(f"Key join references '{join[key]}', which was not provided.")
        for pk_file in primary_keys_map:
            if pk_file not in files:
                raise ValueError(f"Primary key config references '{pk_file}', which was not provided.")

        with tempfile.TemporaryDirectory(prefix="csv_val_") as tmp_dir:
            db_path = Path(tmp_dir) / "validation.db"
            conn = self._open_temp_db(db_path)
            try:
                # Register SQLite tables for every column used in any join OR standalone primary key.
                table_map: dict[tuple[str, str], str] = {}
                pk_keys_to_check: set[tuple[str, str]] = set()
                for join in joins:
                    self._table_for_join_col(conn, table_map, join["sourceFile"], join["sourceColumn"])
                    self._table_for_join_col(conn, table_map, join["targetFile"], join["targetColumn"])
                    pk_keys_to_check.add((join["targetFile"], join["targetColumn"]))
                for pk_file, pk_cols in primary_keys_map.items():
                    for pk_col in pk_cols:
                        self._table_for_join_col(conn, table_map, pk_file, pk_col)
                        pk_keys_to_check.add((pk_file, pk_col))

                # Pass 1: Stream each CSV file once.
                for idx, (filename, file_path) in enumerate(files.items()):
                    join_cols_for_file = {
                        col: tbl for (fname, col), tbl in table_map.items() if fname == filename
                    }
                    summary = self._validate_single_file(
                        conn=conn,
                        file_idx=idx,
                        file_path=file_path,
                        filename=filename,
                        mandatory_cols=mandatory_map.get(filename, []),
                        explicit_types=types_map.get(filename, {}),
                        join_cols_to_track=join_cols_for_file,
                        errors=errors,
                        logger=logger,
                        progress_cb=progress_cb,
                    )
                    file_summaries.append(summary)

                # Pass 2: Check duplicate keys on join target (parent/PK) AND standalone primary_keys.
                # Stream rows from the cursor instead of .fetchall() so RAM stays flat even with millions of dupes.
                for pk_file, pk_col in sorted(pk_keys_to_check):
                    file_header = next(
                        (s["columns"] for s in file_summaries if s["fileName"] == pk_file), []
                    )
                    if pk_col not in file_header:
                        errors.add(
                            "MissingJoinColumn",
                            pk_file,
                            {
                                "column": pk_col,
                                "message": f"Primary/join key column '{pk_col}' not found in '{pk_file}'.",
                            },
                        )
                        continue
                    pk_table = table_map[(pk_file, pk_col)]
                    dup_cursor = conn.execute(
                        f"SELECT value, first_row, occurrences FROM {pk_table} WHERE occurrences > 1 ORDER BY first_row"
                    )
                    dup_key_count = 0
                    for val, first_row, occ in dup_cursor:
                        dup_key_count += 1
                        errors.add(
                            "DuplicateKey",
                            pk_file,
                            {
                                "column": pk_col,
                                "value": val,
                                "rowNumber": first_row,
                                "occurrences": occ,
                                "message": f"Primary/target key '{pk_col}: {val}' appears {occ} times in '{pk_file}'.",
                            },
                        )
                    if dup_key_count:
                        logger.warning(f"[{pk_file}] Found {dup_key_count:,} duplicate PK value(s) in '{pk_col}'.")

                # Pass 3: Check foreign-key referential integrity using SQL LEFT JOIN.
                headers_by_file = {s["fileName"]: s["columns"] for s in file_summaries}
                for join in joins:
                    src_file, src_col = join["sourceFile"], join["sourceColumn"]
                    tgt_file, tgt_col = join["targetFile"], join["targetColumn"]

                    if src_col not in headers_by_file.get(src_file, []):
                        errors.add(
                            "MissingJoinColumn",
                            src_file,
                            {"column": src_col, "message": f"Join column '{src_col}' not found in '{src_file}'."},
                        )
                        continue
                    if tgt_col not in headers_by_file.get(tgt_file, []):
                        continue

                    src_table = table_map[(src_file, src_col)]
                    tgt_table = table_map[(tgt_file, tgt_col)]

                    unique_src, total_valid_fk_rows = conn.execute(
                        f"SELECT COUNT(*), COALESCE(SUM(occurrences), 0) FROM {src_table}"
                    ).fetchone()
                    unique_tgt = conn.execute(f"SELECT COUNT(*) FROM {tgt_table}").fetchone()[0]

                    # Stream missing references from SQLite cursor (no .fetchall() list in RAM!).
                    missing_cursor = conn.execute(
                        f"""
                        SELECT s.value, s.first_row, s.occurrences
                        FROM {src_table} s
                        LEFT JOIN {tgt_table} t ON s.value = t.value
                        WHERE t.value IS NULL
                        ORDER BY s.first_row
                        """
                    )

                    missing_unique_keys = 0
                    total_affected_rows = 0
                    for val, first_row, occ in missing_cursor:
                        missing_unique_keys += 1
                        total_affected_rows += occ
                        errors.add(
                            "MissingRelationship",
                            src_file,
                            {
                                "missingReference": f'{src_col}: {val} not found in "{tgt_file}"',
                                "column": src_col,
                                "targetColumn": tgt_col,
                                "value": val,
                                "rowNumber": first_row,
                                "occurrences": occ,
                            },
                        )

                    # Match percentage uses non-empty, type-valid FK occurrences as denominator.
                    matched_fk_rows = total_valid_fk_rows - total_affected_rows
                    match_pct = (
                        round((matched_fk_rows / total_valid_fk_rows) * 100, 2)
                        if total_valid_fk_rows > 0
                        else 100.0
                    )
                    rel_status = "PASS" if match_pct >= self.relationship_match_threshold else "FAIL"

                    join_summaries.append(
                        {
                            "source": f"{src_col}, {src_file}",
                            "target": f"{tgt_col}, {tgt_file}",
                            "uniqueSourceValues": unique_src,
                            "uniqueTargetValues": unique_tgt,
                            "totalValidSourceRows": total_valid_fk_rows,
                            "matchedSourceRows": matched_fk_rows,
                            "missingUniqueKeys": missing_unique_keys,
                            "affectedRows": total_affected_rows,
                            "matchPercentage": match_pct,
                            "thresholdPercentage": self.relationship_match_threshold,
                            "status": rel_status,
                        }
                    )
                    logger.info(
                        f"Join check ({src_col}, {src_file}) -> ({tgt_col}, {tgt_file}): "
                        f"matched={matched_fk_rows:,}/{total_valid_fk_rows:,} ({match_pct}%, "
                        f"threshold={self.relationship_match_threshold}%) -> {rel_status} | "
                        f"missing_unique={missing_unique_keys:,}, affected_rows={total_affected_rows:,}"
                    )
            finally:
                conn.close()
                logger.debug("Temporary SQLite validation database closed and cleaned up.")

        duration = round(time.perf_counter() - wall_start, 3)
        total_rows = sum(s["totalDataRows"] for s in file_summaries)
        total_errors = sum(errors.counts_by_type.values())
        peak_mem = get_peak_memory_mb()

        report = {
            "jobId": job_id,
            "status": "completed",
            "startedAt": started_at,
            "completedAt": datetime.now().isoformat(timespec="seconds"),
            "durationSeconds": duration,
            "config": {
                "chunkRows": self.chunk_rows,
                "caseInsensitiveDuplicates": self.case_insensitive_duplicates,
                "relationshipMatchThreshold": self.relationship_match_threshold,
                "mandatoryColumns": mandatory_columns or {},
                "keyJoins": key_joins or {},
                "primaryKeys": primary_keys or {},
                "columnTypes": column_types or {},
                "maxErrorSamplesPerGroup": self.max_error_samples,
            },
            "summary": {
                "totalFiles": len(file_summaries),
                "totalDataRows": total_rows,
                "totalErrors": total_errors,
                "errorsByType": dict(sorted(errors.counts_by_type.items())),
                "peakMemoryMB": peak_mem,
                "currentMemoryMB": get_memory_mb(),
                "errorSamplesTruncated": errors.truncated,
            },
            "fileSummaries": file_summaries,
            "joinSummaries": join_summaries,
            "errors": errors.samples,
        }

        report_path = REPORTS_DIR / f"{job_id}_report.json"
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

        logger.info(
            f"Job '{job_id}' finished in {duration}s | rows={total_rows:,} | "
            f"errors={total_errors:,} | peak_RAM={peak_mem} MB | report={report_path.name}"
        )
        return report, report_path, log_path


def _cli() -> None:
    """Allow running the validation engine directly from the terminal."""
    parser = argparse.ArgumentParser(description="Streaming CSV Processing & Validation Engine")
    parser.add_argument("--files", nargs="+", required=True, help="Paths to CSV files")
    parser.add_argument("--mandatory", default="{}", help="Mandatory columns JSON string or path to JSON file")
    parser.add_argument("--joins", default="{}", help="Key joins JSON string or path to JSON file")
    parser.add_argument("--primary-keys", default="{}", help="Optional primary keys JSON string or path to JSON file")
    parser.add_argument("--types", default="{}", help="Optional column types JSON string or path to JSON file")
    parser.add_argument("--match-threshold", type=float, default=RELATIONSHIP_MATCH_THRESHOLD, help="Min FK match percentage to PASS (default: 95)")
    parser.add_argument("--chunk-rows", type=int, default=DEFAULT_CHUNK_ROWS)
    args = parser.parse_args()

    def load_json_arg(value: str) -> dict:
        candidate = Path(value)
        if candidate.exists() and candidate.is_file():
            return json.loads(candidate.read_text(encoding="utf-8"))
        return json.loads(value)

    files = {Path(p).name: Path(p) for p in args.files}
    engine = CSVValidationEngine(
        chunk_rows=args.chunk_rows,
        relationship_match_threshold=args.match_threshold,
    )
    report, report_path, log_path = engine.validate(
        files=files,
        mandatory_columns=load_json_arg(args.mandatory),
        key_joins=load_json_arg(args.joins),
        primary_keys=load_json_arg(args.primary_keys),
        column_types=load_json_arg(args.types),
    )
    print(json.dumps(report["summary"], indent=2))
    print(f"Report saved to: {report_path}")
    print(f"Log saved to:    {log_path}")


if __name__ == "__main__":
    _cli()
