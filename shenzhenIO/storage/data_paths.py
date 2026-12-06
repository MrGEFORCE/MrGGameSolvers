"""Locations for machine-local state and experiment output."""

import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = Path(os.environ.get("SHENZHEN_DATA_DIR") or PROJECT_ROOT / ".local-data").expanduser().resolve()
HISTORY_PATH = DATA_ROOT / "stats.sqlite3"
LOG_ROOT = DATA_ROOT / "logs"
EXPERIMENT_ROOT = DATA_ROOT / "experiments"


def evidence_log_roots(data_root):
    return [data_root / "logs", *sorted(data_root.glob("archives/*/logs"))]
