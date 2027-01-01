"""Tests for the silver layer. Run from the repo folder with: python -m pytest -q

Most tests use tiny hand-made tables, so the expected answer can be checked by eye.
The last two run the real data through bronze and silver in a temporary database.
"""
import duckdb
import numpy as np
import pandas as pd
import pytest

from src.bronze import build_bronze
from src.common import load_config
from src.silver import (build_silver, check_silver, clean_loans, clean_members, correct_fines, parse_dates,
                        parse_money, rule_fine, standardise_code, standardise_label, standardise_postcode)


@pytest.fixture
def config():
    return load_config()


# ------------------------------------------------------------------ single cleaning steps
def test_three_date_formats_give_the_same_date_and_slash_dates_are_day_first():
    parsed = parse_dates(pd.Series(["2025-03-04", "04/03/2025", "4 Mar 2025", ""]))
    assert list(parsed[:3]) == [pd.Timestamp("2025-03-04")] * 3
    assert pd.isna(parsed[3])


def test_a_date_in_an_unknown_format_stops_the_pipeline():
    with pytest.raises(ValueError):
        parse_dates(pd.Series(["2025/03/04"]))


def test_label_spellings_map_to_one_value(config):
    raw = pd.Series(["FICTION", "Fiction ", "nonfiction", "Childrens", "Ref.", "Films"])
    assert list(standardise_label(raw, config["label_maps"]["category"], "category")) == \
        ["Fiction", "Fiction", "Non-fiction", "Children", "Reference", "Film"]


def test_a_new_spelling_stops_the_pipeline(config):
    with pytest.raises(ValueError):
        standardise_label(pd.Series(["Sci-Fi"]), config["label_maps"]["category"], "category")


def test_codes_are_trimmed_and_upper_cased():
    assert list(standardise_code(pd.Series(["b01", " B03", "B05"]))) == ["B01", "B03", "B05"]


def test_postcodes_are_standardised_and_blanks_stay_empty():
    result = standardise_postcode(pd.Series(["zz9 4bh", "ZZ94BH", "ZZ9 4BH", ""]))
    assert list(result[:3]) == ["ZZ9 4BH"] * 3
    assert pd.isna(result[3])


def test_money_loses_the_pound_sign_and_blanks_stay_empty():
    result = parse_money(pd.Series(["£12.50", "3.20", ""]))
    assert list(result[:2]) == [12.5, 3.2]
    assert pd.isna(result[2])


# ------------------------------------------------------------------ fines
def test_rule_fine_follows_the_library_rule(config):
    days_late = pd.Series([3.0, 3.0, 20.0, 5.0, 0.0])
    item_type = pd.Series(["Book", "DVD", "DVD", "Book", "Unknown"])
    category = pd.Series(["Fiction", "Film", "Film", "Children", "Unknown"])
    # Book 3 x £0.20; DVD 3 x £1; DVD capped at £10; Children's never fined; on time is £0 even if the type is unknown
    assert list(rule_fine(days_late, item_type, category, config["fine_rules"])) == [0.6, 3.0, 10.0, 0.0, 0.0]


def test_fine_corrections():
    recorded = pd.Series([-2.8, 600.0, 0.6, np.nan, np.nan, 5.0])
    expected = pd.Series([2.8, 6.0, 0.6, 0.0, np.nan, 0.6])
    returned = pd.Series([True, True, True, True, False, True])
    fine, note = correct_fines(recorded, expected, returned)
    assert fine[0] == 2.8 and note[0] == "sign corrected"
    assert fine[1] == 6.0 and note[1] == "divided by 100"
    assert fine[2] == 0.6 and pd.isna(note[2])                             # correct fine left alone
    assert fine[3] == 0.0 and note[3] == "blank set to 0"                  # returned, rule says £0
    assert pd.isna(fine[4]) and pd.isna(note[4])                           # not returned: fine not known yet
    assert fine[5] == 5.0 and note[5] == "does not match fine rule"        # unexplained: kept, not guessed


# ------------------------------------------------------------------ whole tables
def test_near_duplicate_members_become_one_member(config):
    bronze = pd.DataFrame({
        "member_id": ["M00066", "M00066"], "join_date": ["2020-07-11", "11/07/2020"],
        "age_band": ["18-34", "18-34"], "membership_type": ["Standard", "Standard"],
        "home_branch_id": ["B06", "B06"], "postcode": ["ZZ9 4BH", "zz9 4bh"],
        "_source_file": ["members.csv"] * 2, "_source_row": [67, 68], "_batch_id": ["x"] * 2, "_loaded_at": ["t"] * 2,
    })
    assert len(clean_members(bronze, config)) == 1


def test_loans_keep_invalid_returns_and_orphans_with_flags(config):
    bronze = pd.DataFrame({
        "loan_id": ["L1", "L2", "L3"], "member_id": ["M1", "M1", "M999"], "item_id": ["I1", "I1", "I999"],
        "branch_id": ["b01", " B01", "B01"], "loan_date": ["2025-01-10", "2025-01-10", "2025-01-10"],
        "due_date": ["2025-01-31", "2025-01-31", "2025-01-31"],
        "return_date": ["2025-01-20", "2025-01-05", "2025-01-20"], "fine_charged": ["0.00", "0.00", "0.00"],
        "_source_file": ["loans.csv"] * 3, "_source_row": [1, 2, 3], "_batch_id": ["x"] * 3, "_loaded_at": ["t"] * 3,
    })
    items = pd.DataFrame({"item_id": ["I1"], "item_type": ["Book"], "category": ["Fiction"]})
    members = pd.DataFrame({"member_id": ["M1"]})
    out = clean_loans(bronze, items, members, config).set_index("loan_id")
    assert len(out) == 3                                                   # nothing dropped
    assert out.loc["L2", "return_status"] == "return date invalid" and pd.isna(out.loc["L2", "return_date"])
    assert not out.loc["L3", "member_known"] and not out.loc["L3", "item_known"]
    assert out.loc["L3", "item_type"] == "Unknown"
    assert set(out["branch_id"]) == {"B01"}


# ------------------------------------------------------------------ the real data
@pytest.fixture
def con():
    connection = duckdb.connect()
    yield connection
    connection.close()


def test_every_silver_check_passes_on_the_real_data(con, config):
    build_bronze(con, config)
    build_silver(con, config)
    failed = [check for check, passed, _ in check_silver(con, config) if not passed]
    assert failed == []


def test_running_silver_twice_gives_identical_tables(con, config):
    build_bronze(con, config)
    build_silver(con, config)
    first = {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").df() for t in
             ["silver_branches", "silver_members", "silver_items", "silver_loans"]}
    build_bronze(con, config)
    build_silver(con, config)
    for table, before in first.items():
        assert con.execute(f"SELECT * FROM {table} ORDER BY 1").df().equals(before), f"{table} changed"
