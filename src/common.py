"""Shared helpers: find the repo folder, read the settings, open the database."""
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_config(path=ROOT / "config.yaml"):
    """Read config.yaml into a dictionary."""
    with open(path) as f:
        return yaml.safe_load(f)


def connect(config):
    """Open (or create) the DuckDB database file named in the config."""
    db_path = ROOT / config["database"]
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(db_path))
