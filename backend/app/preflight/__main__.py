"""``python -m app.preflight`` — see ``docs/DATABASE_REHEARSAL.md``.

Reads the database named by ``DATABASE_URL`` (the usual setting, so no
password goes on the command line) and never writes to it.

Exit codes: 0 no errors, 1 errors found, 2 the check could not run.
"""

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.preflight import run, write_expected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.preflight",
        description="Read-only check of a database before a migration or a "
        "side-by-side run.",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument(
        "--skip-files", action="store_true", help="do not ask S3 whether files exist"
    )
    parser.add_argument(
        "--file-limit",
        type=int,
        default=None,
        help="check at most this many files per column",
    )
    parser.add_argument(
        "--counts-out",
        type=Path,
        help="also write the row count of every table to this file",
    )
    parser.add_argument(
        "--compare-counts",
        type=Path,
        help="compare row counts with a file written earlier by --counts-out",
    )
    parser.add_argument(
        "--write-expected",
        action="store_true",
        help="(developers) write expected_schema.json from a fresh database at head",
    )
    args = parser.parse_args(argv)
    url = str(settings.DATABASE_URL)

    try:
        if args.write_expected:
            write_expected(url)
            sys.stdout.write("expected_schema.json written.\n")
            return 0
        before = (
            json.loads(args.compare_counts.read_text()) if args.compare_counts else None
        )
        report = run(
            url,
            check_files=not args.skip_files,
            file_limit=args.file_limit,
            before_counts=before.get("counts", before) if before else None,
        )
    except OperationalError as exc:
        sys.stderr.write(f"Could not reach the database: {exc.orig}\n")
        return 2

    if args.counts_out:
        args.counts_out.write_text(
            json.dumps(
                {"revision": report.revision, "counts": report.counts},
                indent=1,
                sort_keys=True,
            )
            + "\n"
        )
    if args.json:
        sys.stdout.write(json.dumps(report.as_dict(), indent=1) + "\n")
    else:
        sys.stdout.write(report.as_text())
    return 1 if report.errors else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
