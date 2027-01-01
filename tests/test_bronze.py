"""Tests for the bronze layer. Run from the repo folder with: python -m pytest -q"""
import duckdb
import pytest

from src.bronze import build_bronze, check_bronze, file_fingerprint, read_raw_file
from src.common import load_config


@pytest.fixture
def config():
    return load_config()


@pytest.fixture
def con():
    """A temporary in-memory database, so tests never touch data/library.duckdb."""
    connection = duckdb.connect()
    yield connection
    connection.close()


def test_every_bronze_check_passes(con, config):
    build_bronze(con, config)
    failed = [check for check, passed, _ in check_bronze(con, config) if not passed]
    assert failed == []


def test_running_twice_gives_the_same_data(con, config):
    """Safe re-runs: apart from the load time, a second run must give identical tables."""
    build_bronze(con, config)
    first = {name: con.execute(f"SELECT * EXCLUDE (_loaded_at) FROM bronze_{name} ORDER BY _source_row").df()
             for name in config["raw_files"]}
    build_bronze(con, config)
    for name, before in first.items():
        after = con.execute(f"SELECT * EXCLUDE (_loaded_at) FROM bronze_{name} ORDER BY _source_row").df()
        assert after.equals(before), f"bronze_{name} changed on the second run"


def test_blanks_stay_blank(con, config):
    """Bronze must not turn blanks into anything else (the raw loans file has blank return dates)."""
    build_bronze(con, config)
    blanks = con.execute("SELECT COUNT(*) FROM bronze_loans WHERE return_date = ''").fetchone()[0]
    assert blanks > 0


def test_a_file_with_different_columns_is_rejected(tmp_path, config):
    """If next month's file arrives with a renamed column, the load must stop, not carry on."""
    bad_file = tmp_path / "loans.csv"
    bad_file.write_text("loan_id,member_id,item_id,branch,loan_date,due_date,return_date,fine_charged\n"
                        "L1,M1,I1,Abbeygate,2025-01-01,2025-01-22,,\n")
    with pytest.raises(ValueError):
        read_raw_file(bad_file, config["expected_columns"]["loans"])


def test_fingerprint_changes_only_when_the_file_changes(tmp_path):
    f = tmp_path / "file.csv"
    f.write_text("a,b\n1,2\n")
    first = file_fingerprint(f)
    assert file_fingerprint(f) == first
    f.write_text("a,b\n1,3\n")
    assert file_fingerprint(f) != first
