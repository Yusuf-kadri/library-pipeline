"""Run the library pipeline from start to finish: python run_pipeline.py"""
from src.bronze import build_bronze, check_bronze
from src.common import load_config, connect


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

    con.close()
    print("Done")


if __name__ == "__main__":
    main()
