"""Tests for the gold layer. Run from the repo folder with: python -m pytest -q

The first tests build gold from a tiny hand-made silver layer, so every expected number can be
worked out by eye. The last ones run the real data through the whole pipeline.
"""
import duckdb
import pandas as pd
import pytest

from src.bronze import build_bronze
from src.common import load_config
from src.gold import GOLD_TABLES, build_gold, check_gold, export_gold
from src.silver import build_silver


@pytest.fixture
def config():
    return load_config()


@pytest.fixture
def con():
    connection = duckdb.connect()
    yield connection
    connection.close()


def load_tiny_silver(con):
    """Four loans: on time, late, not returned, and one with an unknown member and an invalid return date."""
    tables = {
        "silver_branches": pd.DataFrame({"branch_id": ["B01", "B02"], "branch_name": ["Abbeygate", "Brookfield"],
                                         "area": ["North", "North"]}),
        "silver_members": pd.DataFrame({"member_id": ["M1", "M2"], "age_band": ["Under 12", "60+"]}),
        "silver_items": pd.DataFrame({"item_id": ["I1", "I2"], "home_branch_id": ["B01", "B02"],
                                      "replacement_cost": [10.0, 15.0]}),
        "silver_loans": pd.DataFrame({
            "loan_id": ["L1", "L2", "L3", "L4"],
            "member_id": ["M1", "M2", "M2", "M9"],
            "item_id": ["I1", "I2", "I2", "I1"],
            "branch_id": ["B01", "B01", "B02", "B02"],
            "loan_date": pd.to_datetime(["2025-01-05", "2025-01-10", "2025-02-01", "2025-02-03"]),
            "due_date": pd.to_datetime(["2025-01-26", "2025-01-17", "2025-02-08", "2025-02-24"]),
            "return_date": pd.to_datetime(["2025-01-20", "2025-01-20", None, None]),
            "return_status": ["returned", "returned", "not returned", "return date invalid"],
            "days_late": [0.0, 3.0, None, None],
            "is_late": [False, True, False, False],
            "fine_charged": [0.0, 3.0, None, None],
            "item_type": ["Book", "DVD", "DVD", "Book"],
            "category": ["Children", "Film", "Film", "Children"],
        }),
    }
    for name, df in tables.items():
        con.register("incoming", df)
        con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM incoming")
        con.unregister("incoming")


def test_q1_counts_loans_and_members_per_branch_month(con, config):
    load_tiny_silver(con)
    build_gold(con, config)
    rows = con.execute("SELECT month, branch_id, loans, members_borrowing FROM gold_loans_by_branch_month ORDER BY 1, 2").fetchall()
    assert [(str(m), b, n, k) for m, b, n, k in rows] == [("2025-01-01", "B01", 2, 2), ("2025-02-01", "B02", 2, 2)]


def test_q2_keeps_unknown_members_and_shares_add_to_one(con, config):
    load_tiny_silver(con)
    build_gold(con, config)
    rows = dict(((a, c), (n, s)) for a, c, n, s in
                con.execute("SELECT age_band, category, loans, share_of_age_band FROM gold_loans_by_age_category").fetchall())
    assert rows == {("Under 12", "Children"): (1, 1.0), ("60+", "Film"): (2, 1.0), ("Unknown", "Children"): (1, 1.0)}


def test_q3_uses_returned_loans_only(con, config):
    load_tiny_silver(con)
    build_gold(con, config)
    rows = con.execute("""SELECT item_type, returned_loans, late_returns, late_rate, fines_gbp
                          FROM gold_returns_by_branch_type ORDER BY item_type""").fetchall()
    assert rows == [("Book", 1, 0, 0.0, 0.0), ("DVD", 1, 1, 1.0, 3.0)]      # L3 and L4 left out


def test_q4_follows_the_as_of_date_in_the_config(con, config):
    """Reuse next month: changing as_of_date alone changes what counts as overdue."""
    load_tiny_silver(con)
    build_gold(con, {**config, "as_of_date": "2025-03-01"})
    assert con.execute("SELECT home_branch_id, overdue_items, replacement_value_gbp FROM gold_overdue_by_branch").fetchall() \
        == [("B02", 1, 15.0)]                                                 # L3, owned by B02, £15
    build_gold(con, {**config, "as_of_date": "2025-02-05"})
    assert con.execute("SELECT COUNT(*) FROM gold_overdue_by_branch").fetchone()[0] == 0   # L3 not yet due


def test_every_gold_check_passes_on_the_real_data(con, config):
    build_bronze(con, config)
    build_silver(con, config)
    build_gold(con, config)
    failed = [check for check, passed, _ in check_gold(con, config) if not passed]
    assert failed == []


def test_exported_csv_files_match_the_gold_tables(con, config, tmp_path):
    build_bronze(con, config)
    build_silver(con, config)
    build_gold(con, config)
    written = export_gold(con, {**config, "gold_export_dir": str(tmp_path)})
    assert set(written) == {f"{t}.csv" for t in GOLD_TABLES}
    for table in GOLD_TABLES:
        assert written[f"{table}.csv"] == con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_a_loan_moved_to_the_wrong_branch_is_caught(con, config):
    """The totals still add up, so only the bronze-to-gold branch check can catch this."""
    build_bronze(con, config)
    build_silver(con, config)
    build_gold(con, config)
    con.execute("UPDATE gold_loans_by_branch_month SET loans = loans - 1 WHERE branch_id = 'B01' AND month = DATE '2025-01-01'")
    con.execute("UPDATE gold_loans_by_branch_month SET loans = loans + 1 WHERE branch_id = 'B02' AND month = DATE '2025-01-01'")
    failed = [check for check, passed, _ in check_gold(con, config) if not passed]
    assert failed == ["Q1: loans per branch match a direct count from bronze"]


def test_rounded_shares_are_caught(con, config):
    """Rounding in gold and again in Tableau showed 18-34 Film as 24.4% instead of 24.3% (T48).
    Shares rounded to 4 decimals still add up to 100%, so only the exactness check catches this."""
    build_bronze(con, config)
    build_silver(con, config)
    build_gold(con, config)
    con.execute("UPDATE gold_loans_by_age_category SET share_of_age_band = ROUND(share_of_age_band, 4)")
    failed = [check for check, passed, _ in check_gold(con, config) if not passed]
    assert failed == ["Q2: shares stored exactly, not rounded (D21)"]
