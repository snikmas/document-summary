"""Explicit, bounded local maintenance commands for the SQLite demo store."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from backend.config import get_settings
from backend.jobs import JobRepository


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=settings.database_url)
    parser.add_argument("--older-than-days", type=int, default=settings.retention_days)
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Apply the exact finished-record cleanup after showing its scope.",
    )
    args = parser.parse_args()
    if args.older_than_days < 1:
        parser.error("--older-than-days must be positive")
    repository = JobRepository(args.database_url)
    repository.initialize()
    cutoff = datetime.now(UTC) - timedelta(days=args.older_than_days)
    if not args.confirm:
        print(f"Dry run: finished jobs older than {cutoff.isoformat()} would be removed.")
        return 0
    removed = repository.delete_finished_before(cutoff)
    print(f"Removed {removed} finished job(s) older than {cutoff.isoformat()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
