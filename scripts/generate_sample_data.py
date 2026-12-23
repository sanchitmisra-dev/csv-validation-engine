"""
Generate sample PK/FK CSV datasets for testing and demoing the CSV Validation Engine.

Usage:
    # Small ready-to-demo dataset (with intentional validation errors)
    .venv/bin/python scripts/generate_sample_data.py

    # Real >500 MB benchmark dataset (generates large_customers.csv + large_orders.csv)
    .venv/bin/python scripts/generate_sample_data.py --large-mb 550
"""

import argparse
import csv
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_DIR = BASE_DIR / "sample_data"


def generate_small_dataset() -> None:
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)

    # 1. customers.csv (Parent / PK: customer_id)
    customers_rows = [
        ["customer_id", "full_name", "email", "signup_date", "is_active"],
        ["101", "Aarav Sharma", "aarav@example.com", "2025-01-10", "true"],
        ["102", "Priya Nair", "priya@example.com", "2025-02-14", "true"],
        ["103", "Rohan Verma", "rohan@example.com", "2025-03-01", "false"],
        ["104", "Meera Joshi", "meera@example.com", "2025-03-22", "true"],
        ["105", "Kabir Mehta", "kabir-bad-email", "2025-04-05", "true"],          # Invalid email
        ["106", "Ananya Iyer", "ananya@example.com", "2025-02-30", "true"],        # Invalid calendar date
        ["101", " aarav sharma ", "AARAV@EXAMPLE.COM", "2025-01-10", "true"],      # Case/space duplicate row + dup PK
        ["102", "Priya Nair Dup", "priya2@example.com", "2025-02-15", "true"],     # Duplicate PK only
    ]
    _write_csv(SAMPLE_DIR / "customers.csv", customers_rows)

    # 2. orders.csv (PK: order_id, FK: customer_id -> customers.csv)
    orders_rows = [
        ["order_id", "customer_id", "order_date", "amount", "status"],
        ["5001", "101", "2025-05-01", "499.50", "PAID"],
        ["5002", "102", "2025-05-02", "1250.00", "PAID"],
        ["5003", "103", "2025-05-03", "299.00", "PENDING"],
        ["5004", "999", "2025-05-04", "799.00", "PAID"],          # Missing FK (999 not in customers.csv)
        ["5005", "888", "2025-05-05", "150.00", "PAID"],          # Missing FK (888 not in customers.csv)
        ["5006", "", "2025-05-06", "320.00", "PENDING"],          # Blank mandatory & blank FK
        ["5007", "104", "2025-13-45", "450.00", "PAID"],          # Invalid date
        ["5008", "104", "2025-05-08", "abc", "PAID"],             # Invalid float amount
        ["5009", "101", "2025-05-09", "99.00", ""],               # Empty mandatory status
        ["5001", "101", "2025-05-01", "499.50", "PAID"],          # Exact duplicate row + dup PK
        ["5010", "102", "2025-05-10", "600.00", "PAID", "EXTRA"], # Column count mismatch
    ]
    _write_csv(SAMPLE_DIR / "orders.csv", orders_rows)

    # 3. order_items.csv (FK: order_id -> orders.csv)
    items_rows = [
        ["item_id", "order_id", "product_name", "quantity", "unit_price"],
        ["1", "5001", "Wireless Mouse", "2", "249.75"],
        ["2", "5002", "Mechanical Keyboard", "1", "1250.00"],
        ["3", "5003", "USB-C Cable", "1", "299.00"],
        ["4", "7777", "Laptop Stand", "1", "899.00"],             # Missing FK (7777 not in orders.csv)
        ["5", "5004", "Monitor Light", "two", "799.00"],          # Invalid integer quantity
        ["1", "5001", "Wireless Mouse", "2", "249.75"],           # Duplicate row
    ]
    _write_csv(SAMPLE_DIR / "order_items.csv", items_rows)

    # Sample JSON configs matching the exact PDF format
    mandatory = {
        "customers.csv": "customer_id, full_name, email",
        "orders.csv": "order_id, customer_id, order_date, amount, status",
        "order_items.csv": "item_id, order_id, quantity",
    }
    key_joins = {
        "customer_id, orders.csv": "customer_id, customers.csv",
        "order_id, order_items.csv": "order_id, orders.csv",
    }
    column_types = {
        "customers.csv": {"customer_id": "integer", "email": "email", "signup_date": "date", "is_active": "boolean"},
        "orders.csv": {"order_id": "integer", "customer_id": "integer", "order_date": "date", "amount": "float"},
        "order_items.csv": {"item_id": "integer", "order_id": "integer", "quantity": "integer", "unit_price": "float"},
    }

    (SAMPLE_DIR / "mandatory_columns.json").write_text(json.dumps(mandatory, indent=2), encoding="utf-8")
    (SAMPLE_DIR / "key_joins.json").write_text(json.dumps(key_joins, indent=2), encoding="utf-8")
    (SAMPLE_DIR / "column_types.json").write_text(json.dumps(column_types, indent=2), encoding="utf-8")
    print(f"Generated small PK/FK sample dataset in {SAMPLE_DIR}")


def generate_large_dataset(target_mb: int) -> None:
    """Stream-generate a real >500 MB orders CSV + parent customers CSV."""
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    customers_path = SAMPLE_DIR / "large_customers.csv"
    orders_path = SAMPLE_DIR / "large_orders.csv"

    num_customers = 100_000
    with open(customers_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["customer_id", "full_name", "email", "signup_date"])
        for cid in range(1, num_customers + 1):
            writer.writerow([cid, f"Customer {cid}", f"user{cid}@example.com", "2025-01-15"])

    target_bytes = target_mb * 1024 * 1024
    written_rows = 0
    with open(orders_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["order_id", "customer_id", "order_date", "amount", "status", "notes"])
        note = "Standard shipping order processed via online checkout portal for retail customer"

        oid = 1
        while f.tell() < target_bytes:
            cid = (oid % num_customers) + 1
            date_str = "2025-06-15"
            amount = f"{(oid % 5000) + 19.99:.2f}"
            status = "PAID" if oid % 5 != 0 else "PENDING"

            # Inject realistic defects every ~250k rows
            if oid % 250_000 == 0:
                cid = 9_999_999  # Missing FK
            elif oid % 200_000 == 0:
                date_str = "2025-13-40"  # Invalid date
            elif oid % 150_000 == 0:
                amount = "BAD_AMT"  # Invalid float

            writer.writerow([oid, cid, date_str, amount, status, note])
            written_rows += 1

            # Inject an exact duplicate row every 500k rows
            if oid % 500_000 == 0:
                writer.writerow([oid, cid, date_str, amount, status, note])
                written_rows += 1

            oid += 1

    cust_mb = customers_path.stat().st_size / (1024 * 1024)
    ord_mb = orders_path.stat().st_size / (1024 * 1024)
    print(f"Generated {customers_path.name}: {cust_mb:.1f} MB ({num_customers:,} rows)")
    print(f"Generated {orders_path.name}: {ord_mb:.1f} MB ({written_rows:,} rows)")


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate sample PK/FK CSV files")
    parser.add_argument("--large-mb", type=int, default=0, help="Also generate a large CSV of roughly this size in MB")
    args = parser.parse_args()

    generate_small_dataset()
    if args.large_mb > 0:
        generate_large_dataset(args.large_mb)


if __name__ == "__main__":
    main()
