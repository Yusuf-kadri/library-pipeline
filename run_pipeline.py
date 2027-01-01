"""Run the library pipeline from start to finish: python run_pipeline.py"""
from src.bronze import build_bronze, check_bronze
from src.common import load_config, connect
from src.silver import build_silver, check_silver, silver_summary


def report(layer, results):
    """Print each check and stop the pipeline if any failed."""
    for check, passed, detail in results:
        print(f"  {'PASS' if passed else 'FAIL'}  {check} ({detail})")
    failed = [check for check, passed, _ in results if not passed]
    if failed:
        raise SystemExit(f"{layer} checks failed: {failed}")


def main():
    config = load_config()
    con = connect(config)

    print("Bronze")
    for table, rows in build_bronze(con, config).items():
        print(f"  loaded {table}: {rows:,} rows")
    report("Bronze", check_bronze(con, config))

    print("Silver")
    for table, rows in build_silver(con, config).items():
        print(f"  built {table}: {rows:,} rows")
    report("Silver", check_silver(con, config))
    for item, value in silver_summary(con).items():
        print(f"  {item}: {value}")

    con.close()
    print("Done")


if __name__ == "__main__":
    main()
