"""Gold layer: one business-ready table per business question (docs/decisions.md, Q1 to Q4).

Built in SQL from the silver tables. Loans whose member or item is unknown appear under "Unknown",
so every gold table reconciles back to silver (D19). The gold tables are exported as CSV files for Tableau.
"""
from src.common import ROOT

GOLD_TABLES = {
    # Q1 Demand: loans per branch per month
    "gold_loans_by_branch_month": """
        SELECT DATE_TRUNC('month', l.loan_date)::DATE AS month,
               b.branch_id, b.branch_name, b.area,
               COUNT(*) AS loans,
               COUNT(DISTINCT l.member_id) AS members_borrowing
        FROM silver_loans l
        JOIN silver_branches b USING (branch_id)
        GROUP BY month, b.branch_id, b.branch_name, b.area
        ORDER BY month, branch_id
    """,

    # Q2 Borrowing patterns: loans by age band and category, with each category's share of the age band.
    # Ratios here and in Q3 are stored unrounded; the dashboard rounds them once, for display (D21).
    "gold_loans_by_age_category": """
        SELECT COALESCE(m.age_band, 'Unknown') AS age_band,
               l.category,
               COUNT(*) AS loans,
               COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY COALESCE(m.age_band, 'Unknown')) AS share_of_age_band
        FROM silver_loans l
        LEFT JOIN silver_members m USING (member_id)
        GROUP BY COALESCE(m.age_band, 'Unknown'), l.category
        ORDER BY age_band, category
    """,

    # Q3 Returns: late returns and fines by branch and item type (returned loans only, D13)
    "gold_returns_by_branch_type": """
        SELECT b.branch_id, b.branch_name, l.item_type,
               COUNT(*) AS returned_loans,
               COUNT(*) FILTER (WHERE l.is_late) AS late_returns,
               COUNT(*) FILTER (WHERE l.is_late) / COUNT(*) AS late_rate,
               AVG(l.days_late) FILTER (WHERE l.is_late) AS avg_days_late,
               ROUND(SUM(l.fine_charged), 2) AS fines_gbp
        FROM silver_loans l
        JOIN silver_branches b USING (branch_id)
        WHERE l.return_status = 'returned'
        GROUP BY b.branch_id, b.branch_name, l.item_type
        ORDER BY branch_id, item_type
    """,

    # Q4 Stock at risk: items not returned and past their due date at the as-of date, by owning branch (D18)
    "gold_overdue_by_branch": """
        SELECT COALESCE(i.home_branch_id, 'Unknown') AS home_branch_id,
               COALESCE(b.branch_name, 'Unknown') AS branch_name,
               DATE '{as_of_date}' AS as_of_date,
               COUNT(*) AS overdue_items,
               COUNT(*) FILTER (WHERE DATE_DIFF('day', l.due_date, DATE '{as_of_date}') > 30) AS overdue_over_30_days,
               ROUND(SUM(i.replacement_cost), 2) AS replacement_value_gbp,
               COUNT(*) FILTER (WHERE i.replacement_cost IS NULL) AS items_without_cost
        FROM silver_loans l
        LEFT JOIN silver_items i USING (item_id)
        LEFT JOIN silver_branches b ON b.branch_id = i.home_branch_id
        WHERE l.return_status = 'not returned' AND l.due_date < DATE '{as_of_date}'
        GROUP BY COALESCE(i.home_branch_id, 'Unknown'), COALESCE(b.branch_name, 'Unknown')
        ORDER BY home_branch_id
    """,
}


def build_gold(con, config):
    """Create the four gold tables from silver. Returns {table name: row count}."""
    counts = {}
    for table, sql in GOLD_TABLES.items():
        con.execute(f"CREATE OR REPLACE TABLE {table} AS {sql.format(as_of_date=config['as_of_date'])}")
        counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return counts


def export_gold(con, config):
    """Write each gold table to a CSV file for Tableau. Returns {file name: row count}."""
    out_dir = ROOT / config["gold_export_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    written = {}
    for table in GOLD_TABLES:
        path = out_dir / f"{table}.csv"
        con.execute(f"COPY (SELECT * FROM {table}) TO '{path}' (HEADER, DELIMITER ',')")
        written[path.name] = con.execute(f"SELECT COUNT(*) FROM read_csv('{path}')").fetchone()[0]
    return written


def check_gold(con, config):
    """Reconcile each gold table back to silver. Returns a list of (check, passed, detail)."""
    q = lambda sql: con.execute(sql).fetchone()[0]
    as_of = config["as_of_date"]
    results = []

    silver_loans = q("SELECT COUNT(*) FROM silver_loans")
    q1 = q("SELECT SUM(loans) FROM gold_loans_by_branch_month")
    results.append(("Q1: loans add up to every silver loan", q1 == silver_loans, f"{q1} in gold, {silver_loans} in silver"))
    # An independent path: count loans per branch straight from bronze, skipping silver
    business = ", ".join(config["expected_columns"]["loans"])
    mismatched = q(f"""
        WITH direct AS (SELECT UPPER(TRIM(branch_id)) AS branch_id, COUNT(*) AS loans
                        FROM (SELECT DISTINCT {business} FROM bronze_loans) GROUP BY 1),
             gold AS (SELECT branch_id, SUM(loans) AS loans FROM gold_loans_by_branch_month GROUP BY 1)
        SELECT COUNT(*) FROM direct FULL JOIN gold USING (branch_id)
        WHERE direct.loans IS DISTINCT FROM gold.loans""")
    results.append(("Q1: loans per branch match a direct count from bronze", mismatched == 0, f"{mismatched} branches differ"))
    dup1 = q("SELECT COUNT(*) - COUNT(DISTINCT (month, branch_id)) FROM gold_loans_by_branch_month")
    results.append(("Q1: one row per month and branch", dup1 == 0, f"{dup1} repeated rows"))

    q2 = q("SELECT SUM(loans) FROM gold_loans_by_age_category")
    results.append(("Q2: loans add up to every silver loan", q2 == silver_loans, f"{q2} in gold, {silver_loans} in silver"))
    bad_share = q("""SELECT COUNT(*) FROM (SELECT age_band, SUM(share_of_age_band) AS total
                     FROM gold_loans_by_age_category GROUP BY 1) WHERE ABS(total - 1) > 0.001""")
    results.append(("Q2: category shares add up to 100% in every age band", bad_share == 0, f"{bad_share} age bands off"))
    rounded_share = q("""SELECT COUNT(*) FROM (SELECT share_of_age_band, loans / SUM(loans) OVER (PARTITION BY age_band) AS exact
                         FROM gold_loans_by_age_category) WHERE ABS(share_of_age_band - exact) > 1e-9""")
    results.append(("Q2: shares stored exactly, not rounded (D21)", rounded_share == 0, f"{rounded_share} shares rounded"))

    returned, late, fines = con.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE is_late), ROUND(SUM(fine_charged), 2)
                                           FROM silver_loans WHERE return_status = 'returned'""").fetchone()
    g_returned, g_late, g_fines = con.execute("""SELECT SUM(returned_loans), SUM(late_returns), ROUND(SUM(fines_gbp), 2)
                                                 FROM gold_returns_by_branch_type""").fetchone()
    results.append(("Q3: returned and late loans match silver", (g_returned, g_late) == (returned, late),
                    f"gold {g_returned} returned / {g_late} late, silver {returned} / {late}"))
    results.append(("Q3: fines match silver", abs(g_fines - fines) < 0.01, f"gold £{g_fines:,.2f}, silver £{fines:,.2f}"))
    bad_rate = q("SELECT COUNT(*) FROM gold_returns_by_branch_type WHERE late_rate < 0 OR late_rate > 1")
    results.append(("Q3: late rates between 0 and 1", bad_rate == 0, f"{bad_rate} rows"))
    rounded_rate = q("""SELECT COUNT(*) FROM gold_returns_by_branch_type
                        WHERE ABS(late_rate - late_returns / returned_loans) > 1e-9""")
    results.append(("Q3: late rates stored exactly, not rounded (D21)", rounded_rate == 0, f"{rounded_rate} rates rounded"))

    overdue, value = con.execute(f"""SELECT COUNT(*), ROUND(SUM(i.replacement_cost), 2) FROM silver_loans l
                                     LEFT JOIN silver_items i USING (item_id)
                                     WHERE l.return_status = 'not returned' AND l.due_date < DATE '{as_of}'""").fetchone()
    g_overdue, g_value = con.execute("SELECT SUM(overdue_items), ROUND(SUM(replacement_value_gbp), 2) FROM gold_overdue_by_branch").fetchone()
    results.append(("Q4: overdue items match silver", g_overdue == overdue, f"{g_overdue} in gold, {overdue} in silver"))
    results.append(("Q4: replacement value matches silver", abs(g_value - value) < 0.01, f"gold £{g_value:,.2f}, silver £{value:,.2f}"))
    return results


def gold_summary(con, config):
    """Figures behind the Q4 design, for the test log (not pass/fail checks)."""
    as_of = config["as_of_date"]
    overdue = f"""FROM silver_loans l LEFT JOIN silver_items i USING (item_id)
                  WHERE l.return_status = 'not returned' AND l.due_date < DATE '{as_of}'"""
    q = lambda sql: con.execute(sql).fetchone()[0]
    return {
        "overdue items": q(f"SELECT COUNT(*) {overdue}"),
        "overdue items lent by a branch other than their home branch": q(f"SELECT COUNT(*) {overdue} AND l.branch_id <> i.home_branch_id"),
        "overdue items more than 30 days overdue": q(f"SELECT COUNT(*) {overdue} AND DATE_DIFF('day', l.due_date, DATE '{as_of}') > 30"),
        "overdue items with no replacement cost (unknown item or blank cost)": q(f"SELECT COUNT(*) {overdue} AND i.replacement_cost IS NULL"),
        "  of which unknown items": q(f"SELECT COUNT(*) {overdue} AND NOT l.item_known"),
    }
