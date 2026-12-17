"""Report historical relative dates anchored to unknown source times.

Includes Chinese relative days, weeks/weekdays, months, years and half-years.
The default is a read-only dry-run; --apply explicitly clears unsupported dates.
"""
import argparse
from contextlib import closing
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.EventDateRepair import repair_unknown_event_dates


def main(argv=None):
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="existing initialized memory SQLite database")
    parser.add_argument("--apply", action="store_true", help="apply the reported changes (default: dry-run)")
    args = parser.parse_args(argv)
    try:
        path = args.db.resolve(strict=True)
        # Do not create stores, initialize schema, backfill FTS, or repair on open.
        mode = "rw" if args.apply else "ro"
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            report = repair_unknown_event_dates(db, apply=args.apply)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        parser.exit(1, f"event-date repair failed: {error}\n")


if __name__ == "__main__":
    main()
