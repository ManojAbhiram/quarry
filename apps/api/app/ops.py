"""Local SQLite backup and operator health checks for a Quarry installation."""
import argparse
import code
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def backup_database(source: Path, destination: Path) -> None:
    """Create a consistent snapshot, including committed data still in the WAL."""
    with closing(_read_only(source)) as live:
        os.close(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            with closing(sqlite3.connect(destination)) as snapshot:
                live.backup(snapshot)
                result = snapshot.execute("PRAGMA integrity_check").fetchall()
                if result != [("ok",)]:
                    raise sqlite3.DatabaseError("The backup failed SQLite's integrity check.")
        except BaseException:
            destination.unlink()
            raise


def database_status(source: Path) -> dict:
    with closing(_read_only(source)) as db:
        db.execute("BEGIN")
        jobs = dict(db.execute("SELECT status, count(*) FROM jobs GROUP BY status"))
        oldest_due_age = db.execute("""
            SELECT coalesce(max(round((julianday('now') - julianday(run_at)) * 86400)), 0)
            FROM jobs WHERE status = 'queued' AND julianday(run_at) <= julianday('now')
        """).fetchone()[0]
        failed_last_day = db.execute("""
            SELECT count(*) FROM jobs
            WHERE status = 'failed' AND julianday(json_extract(data, '$.finished_at."$dt"')) >= julianday('now', '-1 day')
        """).fetchone()[0]
        cost, searches, llm = db.execute("""
            SELECT coalesce(sum(cost_usd), 0), coalesce(sum(json_extract(data, '$.serper_calls')), 0),
                   coalesce(sum(json_extract(data, '$.llm_calls')), 0)
            FROM usage_events WHERE julianday(created_at) >= julianday('now', '-1 day')
                AND coalesce(json_extract(data, '$.estimated'), 0) = 0
        """).fetchone()
        held_sends = db.execute("""
            SELECT count(*) FROM outreach_enrollments WHERE status = 'active' AND (
                json_extract(data, '$.send_claim.state') = 'uncertain' OR (
                    json_extract(data, '$.send_claim.state') = 'pending'
                    AND julianday(json_extract(data, '$.send_claim.attempted_at."$dt"')) <= julianday('now', '-10 minutes')
                )
            )
        """).fetchone()[0]
        stale_mailboxes = db.execute("""
            SELECT count(*) FROM outreach_mailboxes WHERE coalesce(json_extract(data, '$.imap_host'), '') != ''
                AND (coalesce(julianday(json_extract(data, '$.imap_last_success_at."$dt"')), 0)
                    < julianday('now', '-30 minutes'))
        """).fetchone()[0]
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "jobs_by_status": jobs,
        "oldest_due_job_seconds": int(oldest_due_age),
        "failed_jobs_last_24h": failed_last_day,
        "held_sends": held_sends,
        "stale_mailboxes": stale_mailboxes,
        "provider_usage_last_24h": {
            "estimated_cost_usd": round(cost, 4), "serper_calls": searches, "llm_calls": llm,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    database = parser.add_mutually_exclusive_group()
    database.add_argument("--database", type=Path, default=Path("/data/quarry.db"))
    database.add_argument("--configured", action="store_true", help="use the API's configured SQLite database")
    subcommands = parser.add_subparsers(dest="command", required=True)
    backup = subcommands.add_parser("backup", help="write a verified snapshot to a new file")
    backup.add_argument("destination", type=Path)
    status = subcommands.add_parser("status", help="print queue and provider usage as JSON")
    status.add_argument("--max-queue-age", type=int, help="exit nonzero when a due job exceeds this age in seconds")
    status.add_argument("--check-outreach", action="store_true", help="exit nonzero for held sends or stale inbox polling")
    subcommands.add_parser("check", help="check the SQLite file and migration table")
    sql = subcommands.add_parser("sql", help="open a read-only database console or execute one SQL statement")
    sql.add_argument("statement", nargs="?")
    args = parser.parse_args()
    if args.configured:
        from sqlalchemy.engine import make_url

        from app.core.config import settings

        url = make_url(settings.DATABASE_URL)
        if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:") or url.query:
            parser.error("--configured requires a SQLite filesystem path; use --database to select a file explicitly")
        args.database = Path(url.database)
    if args.command == "backup":
        backup_database(args.database, args.destination)
        print(args.destination)
        return 0
    if args.command in {"check", "sql"}:
        try:
            with closing(_read_only(args.database)) as db:
                if args.command == "check":
                    result = db.execute("PRAGMA quick_check").fetchall()
                    if result != [("ok",)]:
                        raise sqlite3.DatabaseError(f"SQLite quick_check failed: {result}")
                    db.execute("SELECT version FROM schema_migrations LIMIT 1").fetchone()
                    print("ok")
                elif args.statement is not None:
                    for row in db.execute(args.statement):
                        print(row)
                else:
                    code.interact(
                        banner='Read-only SQLite. Use db.execute("SELECT ...").fetchall(). Exit with exit().',
                        local={"db": db},
                    )
        except sqlite3.Error as error:
            parser.exit(1, f"SQLite: {error}\n")
        return 0
    result = database_status(args.database)
    print(json.dumps(result))
    return int(
        (args.max_queue_age is not None and result["oldest_due_job_seconds"] > args.max_queue_age)
        or (args.check_outreach and (result["held_sends"] > 0 or result["stale_mailboxes"] > 0))
    )


if __name__ == "__main__":
    raise SystemExit(main())
