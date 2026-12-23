"""
Logging setup and a simple Linux memory helper (zero extra libraries).
Writes each validation job's logs to logs/<job_id>.log and also to logs/app.log.
"""

import logging
import resource
import sys
from pathlib import Path

from app.config import LOGS_DIR


def get_memory_mb() -> float:
    """Return current process RAM (RSS) in MB."""
    # On Linux, /proc/self/status gives exact live resident memory (VmRSS).
    status_file = Path("/proc/self/status")
    if status_file.exists():
        for line in status_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return round(kb / 1024, 2)

    # Fallback using Python's built-in resource module (peak RSS).
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(rss / (1024 * 1024), 2)
    return round(rss / 1024, 2)


def get_peak_memory_mb() -> float:
    """Return actual peak RAM usage (VmHWM) of this process in MB."""
    status_file = Path("/proc/self/status")
    if status_file.exists():
        for line in status_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmHWM:"):
                kb = int(line.split()[1])
                return round(kb / 1024, 2)

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(rss / (1024 * 1024), 2)
    return round(rss / 1024, 2)


def create_job_logger(job_id: str) -> tuple[logging.Logger, Path]:
    """Create a dedicated logger writing to both logs/<job_id>.log and logs/app.log."""
    log_path = LOGS_DIR / f"{job_id}.log"
    app_log_path = LOGS_DIR / "app.log"

    logger = logging.getLogger(f"csv_validator.{job_id}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    # Avoid duplicate handlers if the same job_id is re-used.
    if logger.handlers:
        logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    for path, level in ((log_path, logging.DEBUG), (app_log_path, logging.INFO)):
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setLevel(level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger, log_path
