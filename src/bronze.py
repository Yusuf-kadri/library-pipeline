"""Bronze layer: load each raw file exactly as delivered, plus load information.

No cleaning happens here. Every value is kept as text, blanks stay blank, and four columns
are added so any row can be traced back to its file:
    _source_file  the file the row came from
    _source_row   its position in that file (1 = first row after the header)
    _batch_id     a fingerprint of the file's contents: the same files always give the same id
    _loaded_at    when the load ran (UTC)
"""
import hashlib
from datetime import datetime, timezone

import pandas as pd

from src.common import ROOT


def file_fingerprint(path):
    """First 12 characters of the file's SHA-256 hash."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def read_raw_file(path, expected_columns):
    """Read one raw CSV as text and stop if its columns are not the expected ones."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    if list(df.columns) != expected_columns:
        raise ValueError(f"{path.name}: expected columns {expected_columns}, found {list(df.columns)}")
    return df


def build_bronze(con, config):
    """Create one bronze table per raw file. Returns {table name: row count}."""
    raw_dir = ROOT / config["raw_dir"]
    loaded_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    counts = {}

    for name, file_name in config["raw_files"].items():
        path = raw_dir / file_name
        df = read_raw_file(path, config["expected_columns"][name])
        df["_source_file"] = file_name
        df["_source_row"] = range(1, len(df) + 1)
        df["_batch_id"] = file_fingerprint(path)
        df["_loaded_at"] = loaded_at

        # CREATE OR REPLACE rebuilds the table on every run, so re-running gives the same result
        con.register("incoming", df)
        con.execute(f"CREATE OR REPLACE TABLE bronze_{name} AS SELECT * FROM incoming")
        con.unregister("incoming")
        counts[f"bronze_{name}"] = len(df)

    return counts


def check_bronze(con, config):
    """Checks on the bronze tables. Returns a list of (check, passed, detail)."""
    raw_dir = ROOT / config["raw_dir"]
    results = []

    for name, file_name in config["raw_files"].items():
        table = f"bronze_{name}"
        # Row count in the file: lines minus the header
        with open(raw_dir / file_name, encoding="utf-8") as f:
            file_rows = sum(1 for _ in f) - 1
        table_rows = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        results.append((f"{table}: rows match the raw file", table_rows == file_rows,
                        f"{table_rows} in table, {file_rows} in file"))

        missing = con.execute(f"""
            SELECT COUNT(*) FROM {table}
            WHERE _source_file IS NULL OR _source_row IS NULL OR _batch_id IS NULL OR _loaded_at IS NULL
        """).fetchone()[0]
        results.append((f"{table}: load columns filled on every row", missing == 0, f"{missing} rows missing load information"))

    return results
