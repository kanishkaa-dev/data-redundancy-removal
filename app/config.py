"""Configuration for the Data Redundancy Removal System."""

from dataclasses import dataclass
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "cloud_database.db"


@dataclass(frozen=True)
class SystemConfig:
    """Runtime configuration for database connection and classification thresholds."""

    database_url: str = os.environ.get(
        "DATABASE_URL", f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"
    )
    # Candidate retrieval trigger (blocking / fuzzy alert threshold)
    candidate_threshold: float = float(os.environ.get("CANDIDATE_THRESHOLD", "0.45"))
    # Weighted similarity at or above this value is classified as near-redundant
    # when differentiating unique identifiers do not conflict.
    redundancy_threshold: float = float(os.environ.get("REDUNDANCY_THRESHOLD", "0.82"))
    # Host / port for the web server
    host: str = os.environ.get("HOST", "127.0.0.1")
    port: int = int(os.environ.get("PORT", "5000"))
