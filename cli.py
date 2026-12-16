"""Command-line interface for the Data Redundancy Removal System."""

import argparse
import csv
import json
from pathlib import Path
import sys

from app.config import SystemConfig
from app.pipeline import RedundancyRemovalPipeline
from app.server import DEMO_BATCH, create_app


def _load_records_from_file(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("records"), list):
            return data["records"]
        raise ValueError("JSON file must contain an array of objects or {'records': [...]}.")
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    raise ValueError(f"Unsupported file format: {suffix}. Use .json or .csv.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Data Redundancy Removal System CLI"
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLAlchemy DATABASE_URL (defaults to local SQLite cloud DB).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="Start the REST API and web dashboard.")
    sub.add_parser("demo", help="Run the built-in demo batch and print metrics.")
    sub.add_parser("scrub", help="Scan and remove existing redundant records.")
    sub.add_parser("metrics", help="Display current database accuracy & efficiency metrics.")

    ingest_cmd = sub.add_parser("ingest", help="Ingest a JSON or CSV file through validation.")
    ingest_cmd.add_argument("file", type=Path, help="Path to .json or .csv file.")

    args = parser.parse_args(argv)
    config = SystemConfig(database_url=args.db) if args.db else SystemConfig()

    if args.command == "serve":
        app = create_app(config)
        app.run(host=config.host, port=config.port, debug=False)
        return 0

    pipeline = RedundancyRemovalPipeline(config=config)

    if args.command == "demo":
        report = pipeline.ingest_batch(DEMO_BATCH)
        print(json.dumps(report, indent=2))
        print("\nMetrics:")
        print(json.dumps(pipeline.db.get_metrics(), indent=2))
        return 0

    if args.command == "ingest":
        records = _load_records_from_file(args.file)
        report = pipeline.ingest_batch(records)
        print(json.dumps(report, indent=2))
        return 0

    if args.command == "scrub":
        print(json.dumps(pipeline.run_scrub(), indent=2))
        return 0

    if args.command == "metrics":
        print(json.dumps(pipeline.db.get_metrics(), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
