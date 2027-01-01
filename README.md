# Community library data pipeline (IB9SR0)

Bronze → silver → gold pipeline on my generated community library dataset (calendar year 2025),
feeding a Tableau dashboard.

## Data

Generated with the module's generator notebook (layout A).
Raw row counts: branches 8, items 1,200, loans 6,060, members 832.

## How to run

```bash
pip install -r requirements.txt
python run_pipeline.py      # builds the DuckDB tables, runs the checks for each layer, exports gold CSVs
python -m pytest -q         # runs the automated tests
```

Settings (file paths, the as-of date, expected columns) are in `config.yaml`.

## Repository layout

| Path | What it holds |
|---|---|
| `data/raw/` | The generated files, as delivered, with their data dictionary |
| `config.yaml` | Paths, file names, dates and expected columns |
| `run_pipeline.py` | Runs every layer in order and stops if a check fails |
| `src/` | One module per layer (`bronze.py`, `silver.py`, `gold.py`) and shared helpers |
| `outputs/gold/` | The gold tables as CSV files, used by the Tableau dashboard |
| `tests/` | Automated tests (pytest) |
| `notebooks/01_profile.ipynb` | Profiling of the raw files before the pipeline was built |
| `docs/decisions.md` | Business questions and the decisions behind the pipeline |
| `docs/test_log.md` | Every check: what it checked, how, what it showed, and what changed |

## Status

Bronze, silver and gold layers built and tested. Gold tables exported to `outputs/gold/` for the Tableau dashboard.
