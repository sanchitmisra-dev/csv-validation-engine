"""
Central configuration constants for the CSV Validation Engine.
Keeping them in one file makes tuning chunk sizes or limits easy.
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOADS_DIR = BASE_DIR / "uploads"
REPORTS_DIR = BASE_DIR / "reports"
LOGS_DIR = BASE_DIR / "logs"
SAMPLE_DATA_DIR = BASE_DIR / "sample_data"
STATIC_DIR = Path(__file__).resolve().parent / "static"

# Make sure runtime folders always exist.
for folder in (UPLOADS_DIR, REPORTS_DIR, LOGS_DIR, SAMPLE_DATA_DIR):
    folder.mkdir(parents=True, exist_ok=True)

# Streaming / memory tuning
UPLOAD_CHUNK_BYTES = 1024 * 1024   # Read browser uploads 1 MB at a time
DEFAULT_CHUNK_ROWS = 10_000        # Process CSV rows in batches of 10,000
TYPE_SAMPLE_ROWS = 500             # Infer column types from first 500 non-empty values
TYPE_MATCH_THRESHOLD = 0.95        # Lock a strict type only when >=95% of samples match
RELATIONSHIP_MATCH_THRESHOLD = 95.0  # Pass FK relationship check when >=95% of valid FK rows match
MAX_ERROR_SAMPLES_PER_GROUP = 200  # Cap saved sample errors per (file, errorType)

# Supported date / datetime formats checked in order
DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
)

SUPPORTED_TYPES = ("integer", "float", "boolean", "date", "email", "string")
