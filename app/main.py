"""
FastAPI backend for the Large CSV Processing & Validation Engine.

- Streams browser uploads to disk in 1 MB chunks (never loads full file in RAM).
- Also supports local file paths for instant >500 MB testing on the same machine.
- Runs validation jobs in a background thread so HTTP requests never time out.
"""

from __future__ import annotations

import csv
import json
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import (
    DEFAULT_CHUNK_ROWS,
    LOGS_DIR,
    RELATIONSHIP_MATCH_THRESHOLD,
    REPORTS_DIR,
    SAMPLE_DATA_DIR,
    STATIC_DIR,
    UPLOAD_CHUNK_BYTES,
    UPLOADS_DIR,
)
from app.validator import CSVValidationEngine

app = FastAPI(title="Large CSV Processing & Validation Engine", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Simple in-memory job registry (reports and logs are persisted on disk).
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


class LocalValidationRequest(BaseModel):
    file_paths: list[str] = Field(..., min_length=1)
    mandatory_columns: dict = Field(default_factory=dict)
    key_joins: dict = Field(default_factory=dict)
    primary_keys: dict = Field(default_factory=dict)
    column_types: dict = Field(default_factory=dict)
    relationship_match_threshold: float = Field(default=RELATIONSHIP_MATCH_THRESHOLD, ge=0.0, le=100.0)
    chunk_rows: int = Field(default=DEFAULT_CHUNK_ROWS, ge=100, le=200_000)
    case_insensitive_duplicates: bool = True


def _safe_filename(name: str) -> str:
    """Keep only the base filename so uploaded names can never escape uploads/."""
    clean = Path(name).name.strip()
    if not clean or not clean.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail=f"Invalid CSV filename: '{name}'")
    return clean


def _parse_json_field(raw: str, field_label: str) -> dict:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON in {field_label}: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail=f"{field_label} must be a JSON object.")
    return parsed


def _start_job_thread(
    job_id: str,
    files: dict[str, Path],
    mandatory_columns: dict,
    key_joins: dict,
    primary_keys: dict,
    column_types: dict,
    relationship_match_threshold: float,
    chunk_rows: int,
    case_insensitive_duplicates: bool,
    cleanup_dir: Optional[Path] = None,
) -> None:
    """Run CSVValidationEngine inside a background thread and update live status."""
    with JOBS_LOCK:
        JOBS[job_id] = {
            "jobId": job_id,
            "status": "running",
            "createdAt": datetime.now().isoformat(timespec="seconds"),
            "files": list(files.keys()),
            "progress": {"currentFile": "", "currentFileRows": 0, "memoryMB": 0.0},
            "error": None,
            "reportPath": None,
            "logPath": str(LOGS_DIR / f"{job_id}.log"),
        }

    def on_progress(info: dict) -> None:
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["progress"] = info

    def worker() -> None:
        try:
            engine = CSVValidationEngine(
                chunk_rows=chunk_rows,
                case_insensitive_duplicates=case_insensitive_duplicates,
                relationship_match_threshold=relationship_match_threshold,
            )
            _report, report_path, log_path = engine.validate(
                files=files,
                mandatory_columns=mandatory_columns,
                key_joins=key_joins,
                primary_keys=primary_keys,
                column_types=column_types,
                job_id=job_id,
                progress_cb=on_progress,
            )
            with JOBS_LOCK:
                JOBS[job_id]["status"] = "completed"
                JOBS[job_id]["reportPath"] = str(report_path)
                JOBS[job_id]["logPath"] = str(log_path)
        except Exception as exc:
            with JOBS_LOCK:
                JOBS[job_id]["status"] = "failed"
                JOBS[job_id]["error"] = str(exc)
        finally:
            # Remove temporary uploaded copies so disk space stays clean.
            if cleanup_dir and cleanup_dir.exists():
                shutil.rmtree(cleanup_dir, ignore_errors=True)

    threading.Thread(target=worker, daemon=True).start()


@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health_check():
    return {"status": "ok"}


@app.get("/api/sample-preset")
def get_sample_preset():
    """Return paths, headers, and sample JSON rules for the bundled PK/FK dataset."""
    csv_files = sorted(p for p in SAMPLE_DATA_DIR.glob("*.csv") if not p.name.startswith("large_"))
    headers: dict[str, list[str]] = {}
    for path in csv_files:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            first_row = next(csv.reader(handle), [])
            headers[path.name] = [c.strip() for c in first_row]

    mandatory = {}
    joins = {}
    col_types = {}

    if (SAMPLE_DATA_DIR / "mandatory_columns.json").exists():
        mandatory = json.loads((SAMPLE_DATA_DIR / "mandatory_columns.json").read_text(encoding="utf-8"))
    if (SAMPLE_DATA_DIR / "key_joins.json").exists():
        joins = json.loads((SAMPLE_DATA_DIR / "key_joins.json").read_text(encoding="utf-8"))
    if (SAMPLE_DATA_DIR / "column_types.json").exists():
        col_types = json.loads((SAMPLE_DATA_DIR / "column_types.json").read_text(encoding="utf-8"))

    large_files = sorted(str(p) for p in SAMPLE_DATA_DIR.glob("large_*.csv"))

    return {
        "file_paths": [str(p) for p in csv_files],
        "headers": headers,
        "mandatory_columns": mandatory,
        "key_joins": joins,
        "column_types": col_types,
        "large_files": large_files,
    }


@app.post("/api/validate/inspect-local")
def inspect_local_headers(payload: dict):
    """Read only row 1 (header) of local CSV files to populate the visual Join Builder."""
    paths = payload.get("file_paths", [])
    headers: dict[str, list[str]] = {}
    for raw_path in paths:
        p = Path(str(raw_path).strip())
        if not p.exists() or not p.is_file():
            raise HTTPException(status_code=400, detail=f"File not found: '{raw_path}'")
        with open(p, "r", encoding="utf-8-sig", newline="") as handle:
            first_row = next(csv.reader(handle), [])
            headers[p.name] = [c.strip() for c in first_row]
    return {"headers": headers}


@app.post("/api/validate/upload", status_code=202)
async def validate_uploaded_files(
    files: list[UploadFile] = File(...),
    mandatory_columns: str = Form(default="{}"),
    key_joins: str = Form(default="{}"),
    primary_keys: str = Form(default="{}"),
    column_types: str = Form(default="{}"),
    relationship_match_threshold: float = Form(default=RELATIONSHIP_MATCH_THRESHOLD),
    chunk_rows: int = Form(default=DEFAULT_CHUNK_ROWS),
    case_insensitive_duplicates: bool = Form(default=True),
):
    """Stream multiple uploaded CSV files to disk in 1 MB chunks, then validate."""
    if not files:
        raise HTTPException(status_code=400, detail="Please select at least one CSV file.")

    mandatory_dict = _parse_json_field(mandatory_columns, "Mandatory Columns")
    joins_dict = _parse_json_field(key_joins, "Key Joins")
    pk_dict = _parse_json_field(primary_keys, "Primary Keys")
    types_dict = _parse_json_field(column_types, "Column Types")

    job_id = f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    job_upload_dir = UPLOADS_DIR / job_id
    job_upload_dir.mkdir(parents=True, exist_ok=True)

    saved_files: dict[str, Path] = {}
    try:
        for upload in files:
            safe_name = _safe_filename(upload.filename or "")
            dest_path = job_upload_dir / safe_name

            # Stream file to disk in 1 MB chunks (never calls `await upload.read()` without size!).
            with open(dest_path, "wb") as out:
                while True:
                    chunk = await upload.read(UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    out.write(chunk)
            await upload.close()
            saved_files[safe_name] = dest_path
    except Exception:
        shutil.rmtree(job_upload_dir, ignore_errors=True)
        raise

    _start_job_thread(
        job_id=job_id,
        files=saved_files,
        mandatory_columns=mandatory_dict,
        key_joins=joins_dict,
        primary_keys=pk_dict,
        column_types=types_dict,
        relationship_match_threshold=relationship_match_threshold,
        chunk_rows=chunk_rows,
        case_insensitive_duplicates=case_insensitive_duplicates,
        cleanup_dir=job_upload_dir,
    )
    return {"jobId": job_id, "status": "running"}


@app.post("/api/validate/local", status_code=202)
def validate_local_files(payload: LocalValidationRequest):
    """Validate CSV files already sitting on disk (fast for >500 MB demos)."""
    files: dict[str, Path] = {}
    for raw_path in payload.file_paths:
        p = Path(raw_path.strip())
        if not p.exists() or not p.is_file():
            raise HTTPException(status_code=400, detail=f"File not found: '{raw_path}'")
        if p.suffix.lower() != ".csv":
            raise HTTPException(status_code=400, detail=f"Not a CSV file: '{raw_path}'")
        files[p.name] = p

    job_id = f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    _start_job_thread(
        job_id=job_id,
        files=files,
        mandatory_columns=payload.mandatory_columns,
        key_joins=payload.key_joins,
        primary_keys=payload.primary_keys,
        column_types=payload.column_types,
        relationship_match_threshold=payload.relationship_match_threshold,
        chunk_rows=payload.chunk_rows,
        case_insensitive_duplicates=payload.case_insensitive_duplicates,
        cleanup_dir=None,  # Never delete user's local files!
    )
    return {"jobId": job_id, "status": "running"}


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str):
    """Poll live job status, progress, and RSS memory usage."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
        return dict(job)


@app.get("/api/jobs/{job_id}/report")
def get_job_report(job_id: str):
    report_path = REPORTS_DIR / f"{job_id}_report.json"
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="Report not ready or not found.")
    return json.loads(report_path.read_text(encoding="utf-8"))


@app.get("/api/jobs/{job_id}/report/download")
def download_job_report(job_id: str):
    report_path = REPORTS_DIR / f"{job_id}_report.json"
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="Report not found.")
    return FileResponse(report_path, media_type="application/json", filename=report_path.name)


@app.get("/api/jobs/{job_id}/log")
def get_job_log(job_id: str):
    log_path = LOGS_DIR / f"{job_id}.log"
    if not log_path.exists():
        raise HTTPException(status_code=404, detail="Log file not found.")
    return PlainTextResponse(log_path.read_text(encoding="utf-8"))


@app.get("/api/jobs/{job_id}/log/download")
def download_job_log(job_id: str):
    log_path = LOGS_DIR / f"{job_id}.log"
    if not log_path.exists():
        raise HTTPException(status_code=404, detail="Log file not found.")
    return FileResponse(log_path, media_type="text/plain", filename=log_path.name)
