"""
Simple, readable data-type and date validators.

Each function answers one clear yes/no question about a single CSV cell value.
"""

import re
from datetime import datetime

from app.config import DATE_FORMATS, TYPE_MATCH_THRESHOLD

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
BOOLEAN_VALUES = {"true", "false", "yes", "no", "1", "0"}


def is_integer(value: str) -> bool:
    """True for whole numbers like '42' or '-7' (rejects '42.5')."""
    try:
        int(value)
        return "." not in value
    except ValueError:
        return False


def is_float(value: str) -> bool:
    """True for numbers like '10', '10.50', or '-3.2'."""
    try:
        num = float(value)
        # Reject special strings like 'nan' or 'inf'
        return num == num and num not in (float("inf"), float("-inf"))
    except ValueError:
        return False


def is_boolean(value: str) -> bool:
    """True for common boolean text values."""
    return value.strip().lower() in BOOLEAN_VALUES


def is_date(value: str) -> bool:
    """True if value matches a real calendar date (rejects e.g. '2025-02-30')."""
    text = value.strip()
    for fmt in DATE_FORMATS:
        try:
            datetime.strptime(text, fmt)
            return True
        except ValueError:
            continue
    return False


def is_email(value: str) -> bool:
    """Basic email format check."""
    return bool(EMAIL_PATTERN.match(value.strip()))


def is_valid_value(value: str, expected_type: str) -> bool:
    """Check one non-empty cell value against an expected column type."""
    text = value.strip()
    if expected_type == "string":
        return True
    if expected_type == "integer":
        return is_integer(text)
    if expected_type == "float":
        return is_float(text)
    if expected_type == "boolean":
        return is_boolean(text)
    if expected_type == "date":
        return is_date(text)
    if expected_type == "email":
        return is_email(text)
    return True


def infer_column_type(samples: list[str]) -> str:
    """
    Guess a column's type from sampled non-empty values.

    Order matters:
    - Check 'boolean' before 'integer' only when values aren't general numbers
      (e.g. a list of ['0', '1', '2', '3'] should be integer, not boolean!).
    - Lock a strict type only if >= 95% of samples match.
    """
    cleaned = [v.strip() for v in samples if v and v.strip()]
    if not cleaned:
        return "string"

    total = len(cleaned)
    ratio = lambda check: sum(1 for v in cleaned if check(v)) / total

    # Check specific text formats first
    if ratio(is_date) >= TYPE_MATCH_THRESHOLD:
        return "date"
    if ratio(is_email) >= TYPE_MATCH_THRESHOLD:
        return "email"

    # Treat as boolean only when values look like true/false/yes/no (or strictly 0/1)
    if ratio(is_boolean) >= TYPE_MATCH_THRESHOLD:
        has_word_bool = any(v.lower() in {"true", "false", "yes", "no"} for v in cleaned)
        if has_word_bool:
            return "boolean"

    if ratio(is_integer) >= TYPE_MATCH_THRESHOLD:
        return "integer"
    if ratio(is_float) >= TYPE_MATCH_THRESHOLD:
        return "float"

    return "string"
