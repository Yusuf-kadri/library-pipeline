# Decisions

The business questions the pipeline answers, and the decisions behind it. Check IDs (T..) refer to
`docs/test_log.md`; evidence for the data decisions is in `notebooks/01_profile.ipynb`.

## Business questions

No case questions were provided with the data, so these were set to match what a library service manager
would need and what the data can answer. Each question feeds one gold table.

| ID | Question | Gold table |
|---|---|---|
| Q1 | Demand: how many loans does each branch make each month? | `gold_loans_by_branch_month` |
| Q2 | Borrowing patterns: what does each age group borrow? | `gold_loans_by_age_category` |
| Q3 | Returns: how often are items returned late, and how much is fined, by branch and item type? | `gold_returns_by_branch_type` |
| Q4 | Stock at risk: how many items are still out and overdue at the as-of date, and what would they cost to replace? | `gold_overdue_by_branch` |

## Tool and design

| ID | Decision | Why |
|---|---|---|
| D01 | Python and DuckDB, with one database file holding bronze, silver and gold tables | I wanted a setup with no server to run, where I can check every table with plain SQL. DuckDB gives me that in a single file. I didn't use dbt: for a pipeline this size, the extra setup and debugging isn't worth it |
| D02 | Paths, file names and dates are kept in `config.yaml`, not in the code | So the pipeline can be pointed at next month's files by changing settings only |
| D03 | Every table is rebuilt from scratch on each run | Running the pipeline twice gives the same result |
| D04 | `as_of_date` = 29 January 2026, the latest date in the data (T21) | The extract has no date of its own, and "overdue" (Q4) needs a reference date. Kept in `config.yaml` so it can change next month |
| D05 | Bronze keeps every value as text, exactly as delivered (blanks stay blank), and adds four load columns: `_source_file`, `_source_row`, `_batch_id` (a fingerprint of the file) and `_loaded_at` | Bronze is the untouched record of what arrived. Any silver row can be traced to its file and line, and the fingerprint shows whether a re-run used the same files |
| D06 | The columns each file must have are listed in `config.yaml`; bronze stops if a file arrives with different columns | Layouts can change between exports (the generator produces five layouts, e.g. `branch` instead of `branch_id`). Stopping is safer than loading the wrong columns |

## Data decisions

| ID | Decision | Evidence |
|---|---|---|
| D07 | Drop exact duplicate rows in loans and members | T03 |
| D08 | Standardise member join dates and postcodes before removing duplicates, so near-duplicates are caught | T04 |
| D09 | Parse the three date formats explicitly; slash dates as day first | T05 to T07, T14 |
| D10 | Trim and upper-case `branch_id`; map category and age band spellings to their standard values | T08, T13 |
| D11 | Correct the 6 negative fines (absolute value) and the 3 fines 100 times too large (divide by 100), and flag all 9 | T12, T16 to T19 |
| D12 | Blank fines on returned loans become £0; blank fines on unreturned loans stay empty | T20 |
| D13 | Loans with a return date before the loan date get the status "return date invalid" and are left out of lateness (Q3) and overdue (Q4) figures | T15 |
| D14 | Loans whose member or item is missing from the master tables are kept, with details set to "Unknown" and flagged, so loan totals still reconcile | T13 |

## Silver design

| ID | Decision | Why |
|---|---|---|
| D15 | The standard spellings for labels and the fine rule live in `config.yaml`. A date in an unknown format or a label with no standard spelling stops the pipeline | A new spelling next month is then added to the settings, not guessed by the code. Stopping is safer than loading a value nobody has checked |
| D16 | A fine is only corrected when it matches the fine rule exactly (sign error or 100 times too large). Any other fine that differs from the rule is kept and noted in `fine_note` for review. An on-time return is never fined, even when the item type is unknown | I can explain every correction from the data, and anything unexpected is flagged rather than changed. The on-time rule came from a reconciliation gap (T33) |
| D17 | Silver keeps `_source_file`, `_source_row` and `_batch_id` but drops the bronze load time | Each silver row can still be traced to its line in the raw file, and a re-run gives identical silver tables (T36) |

## Gold design

| ID | Decision | Why |
|---|---|---|
| D18 | Q4 counts an overdue item under the branch that owns it (its home branch), not the branch that lent it. Overdue means not returned and due before `as_of_date`; items more than 30 days overdue are counted separately | Q4 is about stock and replacement cost, which fall on the owning branch. The choice matters: 209 of the 249 overdue items were lent by a different branch (T43). The 30-day split shows which items are more likely lost without claiming they are |
| D19 | Gold keeps loans with an unknown member or item, under "Unknown" | Every gold table then reconciles to silver (T39 to T44), and the dashboard can filter "Unknown" out where it gets in the way |
| D20 | Gold tables are exported to `outputs/gold/` as CSV files only after every check has passed, and the CSVs are committed | Tableau never reads figures that failed a check, and every number on the dashboard can be traced to a file and column in the repo |
| D21 | Ratios (Q2 shares, Q3 late rates and average days late) are stored unrounded in gold. Money keeps 2 decimals. Rounding happens once, on the dashboard | When I checked the dashboard against gold, 2 of the 35 Q2 cells were 0.1 points out. 309 of 1,269 loans is 24.3499%, so 18-34 Film should show 24.3%, but gold had already rounded it to 0.2435 and Tableau rounded that again to 24.4% (T48). Pennies are exact, so money is safe at 2 decimals. A check now fails if a ratio is rounded in gold (T49) |

## Dashboard design

| ID | Decision | Why |
|---|---|---|
| D22 | Each gold table is its own data source in Tableau, not joined to the others | The four tables are at different levels (branch and month, age band and category, branch and item type, branch). Joining them would repeat rows and inflate every total |
| D23 | The Q3 late rate on the dashboard is calculated from the counts, `SUM([Late Returns]) / SUM([Returned Loans])`, and the gold `late_rate` column is hidden in Tableau | `late_rate` is a rate per branch and item type. Added up across item types it gives Fairholme 78.8%, and averaged it gives 13.4% overall instead of 15.9%. Working from the counts gives the right rate at any level. I hid the column after it ended up in a tooltip by mistake (T48) |
