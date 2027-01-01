"""Silver layer: cleaned, de-duplicated tables built from bronze.

Each cleaning step is a small function that takes a column or table and returns a new one, so it can be
tested on a tiny example (tests/test_silver.py). Decision IDs (D..) refer to docs/decisions.md.

Nothing is fixed blindly: a date in an unknown format or a label with no standard spelling stops the
pipeline, and a fine is only corrected when it matches the fine rule exactly.
"""
import pandas as pd

LOAD_COLUMNS = ["_source_file", "_source_row", "_batch_id", "_loaded_at"]
RETURN_STATUSES = ["returned", "not returned", "return date invalid"]


# ------------------------------------------------------------------ cleaning steps
def parse_dates(s):
    """D09: parse ISO (2025-01-31), day-first slash (31/01/2025) and '31 Jan 2025'. Blanks become NaT."""
    s = s.str.strip()
    iso = pd.to_datetime(s.where(s.str.match(r"^\d{4}-\d{2}-\d{2}$")), format="%Y-%m-%d", errors="coerce")
    slash = pd.to_datetime(s.where(s.str.match(r"^\d{2}/\d{2}/\d{4}$")), format="%d/%m/%Y", errors="coerce")
    text = pd.to_datetime(s.where(s.str.match(r"^\d{1,2} [A-Za-z]{3} \d{4}$")), format="%d %b %Y", errors="coerce")
    parsed = iso.fillna(slash).fillna(text)
    unknown = s[(s != "") & parsed.isna()]
    if len(unknown):
        raise ValueError(f"dates in an unknown format: {sorted(unknown.unique())[:5]}")
    return parsed


def standardise_label(s, mapping, column):
    """D10: map each spelling to its standard value. Stops if a value has no entry in the map."""
    standard = s.str.strip().str.lower().map(mapping)
    unknown = s[standard.isna()]
    if len(unknown):
        raise ValueError(f"{column}: values with no standard spelling in config.yaml: {sorted(unknown.unique())}")
    return standard


def standardise_code(s):
    """D10: trim spaces and upper-case an ID code ('b01', ' B01' -> 'B01')."""
    return s.str.strip().str.upper()


def standardise_postcode(s):
    """Upper case with one space before the last three characters ('zz94bh' -> 'ZZ9 4BH'). Blanks stay empty."""
    compact = s.str.upper().str.replace(" ", "", regex=False)
    return (compact.str[:-3] + " " + compact.str[-3:]).where(compact != "")


def parse_money(s):
    """Strip the £ sign and convert to a number ('£12.50' -> 12.5). Blanks stay empty."""
    text = s.str.strip().str.replace("£", "", regex=False)
    return pd.to_numeric(text.where(text != ""), errors="raise")


def drop_duplicate_rows(df):
    """D07: drop rows that repeat every business column. Load columns are ignored, because a
    duplicate row sits on a different line of the file and so has a different _source_row."""
    business_columns = [c for c in df.columns if c not in LOAD_COLUMNS]
    return df.drop_duplicates(subset=business_columns).reset_index(drop=True)


def require_unique(df, key, table):
    """Stop if a key is missing or repeated."""
    if df[key].isna().any() or df[key].duplicated().any():
        raise ValueError(f"{table}: {key} is not unique after cleaning")


def rule_fine(days_late, item_type, category, rules):
    """The fine the library's rule gives: days late x daily rate, capped, nothing for fine-free categories.
    A loan returned on time is never fined, even if its item type is unknown. Otherwise an unknown
    item type gives no rule fine (NaN), because its daily rate is not known."""
    fine = (days_late * item_type.map(rules["per_day"])).clip(upper=rules["cap"]).round(2)
    fine = fine.where(days_late != 0, 0.0)
    return fine.where(~category.isin(rules["fine_free_categories"]), 0.0)


def correct_fines(recorded, expected, returned):
    """D11 and D12. Returns the cleaned fine and a note on anything changed or doubtful.
    - negative fine equal to the rule fine with a minus sign  -> sign corrected
    - fine exactly 100 times the rule fine                     -> divided by 100
    - blank fine on a returned loan where the rule gives £0   -> set to 0
    - any other fine that differs from the rule                -> kept, noted for review
    """
    fine = recorded.copy()
    note = pd.Series(pd.NA, index=recorded.index, dtype="object")

    sign = (recorded < 0) & ((-recorded).round(2) == expected)
    fine[sign] = -recorded[sign]
    note[sign] = "sign corrected"

    x100 = (recorded > 0) & (recorded != expected) & ((recorded / 100).round(2) == expected)
    fine[x100] = recorded[x100] / 100
    note[x100] = "divided by 100"

    blank = recorded.isna() & returned & (expected == 0)
    fine[blank] = 0.0
    note[blank] = "blank set to 0"

    doubtful = note.isna() & fine.notna() & expected.notna() & (fine.round(2) != expected)
    note[doubtful] = "does not match fine rule"
    return fine, note


# ------------------------------------------------------------------ one function per table
def clean_branches(bronze):
    out = bronze.copy()
    out["branch_id"] = standardise_code(out["branch_id"])
    out["opened_year"] = out["opened_year"].astype(int)
    out = drop_duplicate_rows(out)
    require_unique(out, "branch_id", "silver_branches")
    return out


def clean_members(bronze, config):
    """D08: standardise first, so near-duplicates become exact duplicates, then drop them."""
    out = bronze.copy()
    out["join_date"] = parse_dates(out["join_date"])
    out["age_band"] = standardise_label(out["age_band"], config["label_maps"]["age_band"], "age_band")
    out["membership_type"] = out["membership_type"].str.strip()
    out["home_branch_id"] = standardise_code(out["home_branch_id"])
    out["postcode"] = standardise_postcode(out["postcode"])
    out = drop_duplicate_rows(out)
    require_unique(out, "member_id", "silver_members")
    return out


def clean_items(bronze, config):
    out = bronze.copy()
    out["item_type"] = out["item_type"].str.strip()
    out["category"] = standardise_label(out["category"], config["label_maps"]["category"], "category")
    out["replacement_cost"] = parse_money(out["replacement_cost"])
    out["home_branch_id"] = standardise_code(out["home_branch_id"])
    out = drop_duplicate_rows(out)
    require_unique(out, "item_id", "silver_items")
    return out


def clean_loans(bronze, items, members, config):
    out = drop_duplicate_rows(bronze)
    require_unique(out, "loan_id", "silver_loans")
    out["branch_id"] = standardise_code(out["branch_id"])
    for col in ["loan_date", "due_date", "return_date"]:
        out[col] = parse_dates(out[col])

    # D13: a return dated before the loan is impossible; keep the loan but not the date
    invalid = out["return_date"] < out["loan_date"]
    out["return_status"] = "returned"
    out.loc[out["return_date"].isna(), "return_status"] = "not returned"
    out.loc[invalid, "return_status"] = "return date invalid"
    out.loc[invalid, "return_date"] = pd.NaT

    # D14: keep loans whose member or item is missing from the master tables, and flag them
    rows_before = len(out)
    out = out.merge(items[["item_id", "item_type", "category"]], on="item_id", how="left")
    if len(out) != rows_before:
        raise ValueError("silver_loans: joining items changed the number of loans")
    out["item_known"] = out["item_type"].notna()
    out["member_known"] = out["member_id"].isin(members["member_id"])
    out[["item_type", "category"]] = out[["item_type", "category"]].fillna("Unknown")

    # Lateness, judged on returned loans only
    returned = out["return_status"] == "returned"
    out["days_late"] = (out["return_date"] - out["due_date"]).dt.days.clip(lower=0)
    out["is_late"] = returned & (out["return_date"] > out["due_date"])

    # D11, D12: fines
    expected = rule_fine(out["days_late"], out["item_type"], out["category"], config["fine_rules"])
    out["fine_charged"], out["fine_note"] = correct_fines(parse_money(out["fine_charged"]), expected, returned)

    columns = ["loan_id", "member_id", "item_id", "branch_id", "loan_date", "due_date", "return_date",
               "return_status", "days_late", "is_late", "fine_charged", "fine_note", "item_type", "category",
               "item_known", "member_known", "_source_file", "_source_row", "_batch_id"]
    return out[columns]


# ------------------------------------------------------------------ build and check
def write_table(con, name, df, date_columns=()):
    """Write a DataFrame to DuckDB, storing date columns as DATE and dropping the bronze load time,
    so a re-run produces identical silver tables."""
    df = df.drop(columns=["_loaded_at"], errors="ignore")
    casts = ", ".join(f"CAST({c} AS DATE) AS {c}" for c in date_columns)
    select = f"SELECT * REPLACE ({casts}) FROM incoming" if casts else "SELECT * FROM incoming"
    con.register("incoming", df)
    con.execute(f"CREATE OR REPLACE TABLE {name} AS {select}")
    con.unregister("incoming")


def build_silver(con, config):
    """Create the four silver tables from bronze. Returns {table name: row count}."""
    bronze = {name: con.execute(f"SELECT * FROM bronze_{name}").df() for name in config["raw_files"]}

    branches = clean_branches(bronze["branches"])
    members = clean_members(bronze["members"], config)
    items = clean_items(bronze["items"], config)
    loans = clean_loans(bronze["loans"], items, members, config)

    write_table(con, "silver_branches", branches)
    write_table(con, "silver_members", members, ["join_date"])
    write_table(con, "silver_items", items)
    write_table(con, "silver_loans", loans, ["loan_date", "due_date", "return_date"])
    return {"silver_branches": len(branches), "silver_members": len(members),
            "silver_items": len(items), "silver_loans": len(loans)}


def check_silver(con, config):
    """Checks on the silver tables. Returns a list of (check, passed, detail)."""
    q = lambda sql: con.execute(sql).fetchone()[0]
    results = []

    for table, key in [("silver_branches", "branch_id"), ("silver_members", "member_id"),
                       ("silver_items", "item_id"), ("silver_loans", "loan_id")]:
        bad = q(f"SELECT COUNT(*) - COUNT(DISTINCT {key}) + COUNT(*) FILTER (WHERE {key} IS NULL) FROM {table}")
        results.append((f"{table}: {key} unique and never empty", bad == 0, f"{bad} problem rows"))

    business = [c for c in config["expected_columns"]["loans"]]
    expected_loans = q(f"SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(business)} FROM bronze_loans)")
    silver_loans = q("SELECT COUNT(*) FROM silver_loans")
    results.append(("silver_loans: one row per distinct bronze loan", silver_loans == expected_loans,
                    f"{silver_loans} in silver, {expected_loans} distinct in bronze"))

    expected_members = q("SELECT COUNT(DISTINCT member_id) FROM bronze_members")
    silver_members = q("SELECT COUNT(*) FROM silver_members")
    results.append(("silver_members: one row per member in bronze", silver_members == expected_members,
                    f"{silver_members} in silver, {expected_members} distinct member_ids in bronze"))

    missing_dates = q("SELECT COUNT(*) FROM silver_loans WHERE loan_date IS NULL OR due_date IS NULL")
    results.append(("silver_loans: every loan has a loan date and a due date", missing_dates == 0, f"{missing_dates} missing"))

    allowed = ", ".join(f"'{s}'" for s in RETURN_STATUSES)
    bad_status = q(f"SELECT COUNT(*) FROM silver_loans WHERE return_status NOT IN ({allowed}) OR return_status IS NULL")
    results.append(("silver_loans: return_status is one of the allowed values", bad_status == 0, f"{bad_status} rows"))

    bad_returns = q("SELECT COUNT(*) FROM silver_loans WHERE return_date < loan_date")
    results.append(("silver_loans: no return dated before its loan", bad_returns == 0, f"{bad_returns} rows"))

    cap = config["fine_rules"]["cap"]
    bad_fines = q(f"SELECT COUNT(*) FROM silver_loans WHERE fine_charged < 0 OR fine_charged > {cap}")
    results.append((f"silver_loans: fines between £0 and the £{cap:.0f} cap", bad_fines == 0, f"{bad_fines} rows"))

    orphan_branches = q("SELECT COUNT(*) FROM silver_loans WHERE branch_id NOT IN (SELECT branch_id FROM silver_branches)")
    results.append(("silver_loans: every branch_id exists in silver_branches", orphan_branches == 0, f"{orphan_branches} rows"))

    bad_membership = q("""SELECT COUNT(*) FROM silver_members
        WHERE (membership_type = 'Junior' AND age_band NOT IN ('Under 12', '12-17'))
           OR (membership_type = 'Concession' AND age_band <> '60+')""")
    results.append(("silver_members: membership type consistent with age band", bad_membership == 0, f"{bad_membership} rows"))

    doubtful = q("SELECT COUNT(*) FROM silver_loans WHERE fine_note = 'does not match fine rule'")
    results.append(("silver_loans: every fine matches the fine rule or was corrected", doubtful == 0,
                    f"{doubtful} fines left for review"))
    return results


def silver_summary(con):
    """Counts of what silver changed, for the test log (not pass/fail checks)."""
    q = lambda sql: con.execute(sql).fetchall()
    return {
        "return_status": dict(q("SELECT return_status, COUNT(*) FROM silver_loans GROUP BY 1 ORDER BY 1")),
        "fine_note": dict(q("SELECT fine_note, COUNT(*) FROM silver_loans WHERE fine_note IS NOT NULL GROUP BY 1 ORDER BY 1")),
        "unknown member": q("SELECT COUNT(*) FROM silver_loans WHERE NOT member_known")[0][0],
        "unknown item": q("SELECT COUNT(*) FROM silver_loans WHERE NOT item_known")[0][0],
    }
