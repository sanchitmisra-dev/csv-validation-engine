"""
Tests for the streaming CSV Validation Engine and FastAPI endpoints.
"""

import csv
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.type_checks import infer_column_type, is_date, is_email, is_float, is_integer
from app.validator import CSVValidationEngine, parse_key_joins, parse_mandatory_columns


def _write_csv(path: Path, rows: list[list[str]]) -> Path:
    with open(path, "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)
    return path


def test_type_check_helpers():
    assert is_integer("42") and not is_integer("42.5")
    assert is_float("42.5") and not is_float("nan")
    assert is_date("2025-05-12") and not is_date("2025-02-30")
    assert is_email("test@example.com") and not is_email("not-an-email")
    assert infer_column_type(["1", "2", "3", "4", "0"]) == "integer"
    assert infer_column_type(["true", "false", "TRUE", "FALSE"]) == "boolean"
    assert infer_column_type(["2025-01-01", "2025-01-02", "2025-01-03"]) == "date"


def test_config_parsers():
    mandatory = parse_mandatory_columns({"a.csv": "col1, col2", "b.csv": "col3"})
    assert mandatory == {"a.csv": ["col1", "col2"], "b.csv": ["col3"]}

    joins = parse_key_joins({"cid, orders.csv": "id, customers.csv"})
    assert joins == [
        {
            "sourceFile": "orders.csv",
            "sourceColumn": "cid",
            "targetFile": "customers.csv",
            "targetColumn": "id",
        }
    ]


def test_engine_catches_all_error_types(tmp_path):
    customers = _write_csv(
        tmp_path / "customers.csv",
        [
            ["customer_id", "email", "signup_date"],
            ["1", "a@example.com", "2025-01-01"],
            ["2", "b@example.com", "2025-01-02"],
            ["2", "dup@example.com", "2025-01-03"],  # DuplicateKey
        ],
    )
    orders = _write_csv(
        tmp_path / "orders.csv",
        [
            ["order_id", "customer_id", "amount", "order_date"],
            ["10", "1", "100.5", "2025-02-01"],
            ["10", "1", "100.5", "2025-02-01"],       # DuplicateRecord
            ["11", "999", "200.0", "2025-02-02"],     # MissingRelationship
            ["12", "", "50.0", "2025-02-03"],         # EmptyMandatoryValue + MissingKeyValue
            ["13", "2", "oops", "2025-02-30"],        # InvalidDataType + InvalidDateFormat
            ["14", "2", "10.0", "2025-02-04", "X"],   # ColumnCountMismatch
        ],
    )

    engine = CSVValidationEngine(chunk_rows=2)  # Tiny chunk size forces cross-chunk SQLite dupe/FK checks
    report, report_path, log_path = engine.validate(
        files={"customers.csv": customers, "orders.csv": orders},
        mandatory_columns={
            "customers.csv": "customer_id, missing_col",
            "orders.csv": "order_id, customer_id",
        },
        key_joins={"customer_id, orders.csv": "customer_id, customers.csv"},
        column_types={
            "orders.csv": {"amount": "float", "order_date": "date"},
        },
        job_id="pytest_all_errors",
    )

    try:
        err_types = report["summary"]["errorsByType"]
        assert err_types["MissingMandatoryColumn"] == 1
        assert err_types["DuplicateKey"] == 1
        assert err_types["DuplicateRecord"] == 1
        assert err_types["MissingRelationship"] == 1
        assert err_types["EmptyMandatoryValue"] == 1
        assert err_types["MissingKeyValue"] == 1
        assert err_types["InvalidDataType"] == 1
        assert err_types["InvalidDateFormat"] == 1
        assert err_types["ColumnCountMismatch"] == 1

        # Verify PDF sample format keys are present
        rel_err = next(e for e in report["errors"] if e["ErrorType"] == "MissingRelationship")
        assert rel_err["fileName"] == "orders.csv"
        assert '999 not found in "customers.csv"' in rel_err["missingReference"]

        assert report_path.exists()
        assert log_path.exists()
    finally:
        report_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)


def test_cross_chunk_duplicate_detection(tmp_path):
    rows = [["id", "name"]]
    for i in range(1, 25):
        rows.append([str(i), f"Person {i}"])
    # Add row matching row #1 AFTER multiple chunks!
    rows.append(["1", " person 1 "])
    csv_path = _write_csv(tmp_path / "people.csv", rows)

    engine = CSVValidationEngine(chunk_rows=5, case_insensitive_duplicates=True)
    report, report_path, log_path = engine.validate(
        files={"people.csv": csv_path},
        job_id="pytest_cross_chunk",
    )
    try:
        assert report["summary"]["errorsByType"].get("DuplicateRecord") == 1
        dup = report["errors"][0]
        assert dup["duplicateOfRow"] == 2
        assert dup["rowNumber"] == 26
    finally:
        report_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)


def test_api_upload_and_poll(tmp_path):
    c_path = _write_csv(tmp_path / "c.csv", [["id"], ["1"], ["2"]])
    o_path = _write_csv(tmp_path / "o.csv", [["oid", "cid"], ["10", "1"], ["11", "99"]])

    client = TestClient(app)
    with open(c_path, "rb") as fc, open(o_path, "rb") as fo:
        res = client.post(
            "/api/validate/upload",
            files=[
                ("files", ("c.csv", fc, "text/csv")),
                ("files", ("o.csv", fo, "text/csv")),
            ],
            data={
                "mandatory_columns": json.dumps({"o.csv": "oid, cid"}),
                "key_joins": json.dumps({"cid, o.csv": "id, c.csv"}),
            },
        )
    assert res.status_code == 202
    job_id = res.json()["jobId"]

    for _ in range(40):
        status = client.get(f"/api/jobs/{job_id}").json()
        if status["status"] != "running":
            break
        time.sleep(0.1)

    assert status["status"] == "completed"
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["summary"]["errorsByType"]["MissingRelationship"] == 1
    assert "o.csv" in client.get(f"/api/jobs/{job_id}/log").text

    # Cleanup generated artifacts from test
    Path(status["reportPath"]).unlink(missing_ok=True)
    Path(status["logPath"]).unlink(missing_ok=True)


def test_relationship_threshold_and_standalone_primary_keys(tmp_path):
    customers = _write_csv(
        tmp_path / "customers.csv",
        [["customer_id"], ["1"], ["2"], ["3"]],
    )
    # 100 data rows? Keep small & exact: 20 valid FKs (19 matched, 1 missing = 95.0% PASS)
    # plus 1 blank FK and 1 malformed FK ('BAD') which MUST NOT count in denominator!
    order_rows = [["order_id", "customer_id"]]
    for oid in range(1, 20):
        order_rows.append([str(oid), "1"])
    order_rows.append(["20", "999"])   # Valid integer, missing parent (1/20 missing -> 95%!)
    order_rows.append(["21", ""])      # Blank FK (excluded from denominator)
    order_rows.append(["22", "BAD"])   # Malformed int FK (excluded from denominator)
    order_rows.append(["22", "2"])     # Duplicate standalone PK order_id=22!
    # Wait: make total valid matched = 20, missing = 1? Let's check:
    # rows 1..19 (19 matched) + row 22 dup (1 matched) = 20 matched, 1 missing -> 20/21 = 95.24% PASS!
    orders = _write_csv(tmp_path / "orders.csv", order_rows)

    engine = CSVValidationEngine(relationship_match_threshold=95.0)
    report, report_path, log_path = engine.validate(
        files={"customers.csv": customers, "orders.csv": orders},
        key_joins={"customer_id, orders.csv": "customer_id, customers.csv"},
        primary_keys={
            "orders.csv": "order_id",          # Standalone PK (not targeted by any join!)
            "customers.csv": "customer_id",    # Overlaps join target -> should not duplicate!
        },
        column_types={"orders.csv": {"order_id": "integer", "customer_id": "integer"}},
        job_id="pytest_threshold_pk",
    )
    try:
        join = report["joinSummaries"][0]
        assert join["totalValidSourceRows"] == 21
        assert join["matchedSourceRows"] == 20
        assert join["missingUniqueKeys"] == 1
        assert join["affectedRows"] == 1
        assert join["matchPercentage"] == 95.24
        assert join["status"] == "PASS"

        # Standalone PK order_id=22 caught as DuplicateKey!
        dup_pks = [e for e in report["errors"] if e["ErrorType"] == "DuplicateKey"]
        assert len(dup_pks) == 1
        assert dup_pks[0]["fileName"] == "orders.csv"
        assert dup_pks[0]["column"] == "order_id"
        assert dup_pks[0]["value"] == "22"

        # 'BAD' was reported only as InvalidDataType, NOT MissingRelationship!
        missing_rels = [e for e in report["errors"] if e["ErrorType"] == "MissingRelationship"]
        assert len(missing_rels) == 1
        assert missing_rels[0]["value"] == "999"
    finally:
        report_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)

    # Same data with stricter 98% threshold must FAIL.
    strict_engine = CSVValidationEngine(relationship_match_threshold=98.0)
    strict_report, s_rep_path, s_log_path = strict_engine.validate(
        files={"customers.csv": customers, "orders.csv": orders},
        key_joins={"customer_id, orders.csv": "customer_id, customers.csv"},
        column_types={"orders.csv": {"order_id": "integer", "customer_id": "integer"}},
        job_id="pytest_threshold_fail",
    )
    try:
        assert strict_report["joinSummaries"][0]["status"] == "FAIL"
    finally:
        s_rep_path.unlink(missing_ok=True)
        s_log_path.unlink(missing_ok=True)
