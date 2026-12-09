import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import jobs, usage
from app.ops import backup_database, database_status


async def test_backup_restores_committed_wal_data_and_preserves_existing_files(db, tmp_path):
    source = tmp_path / "test.db"
    snapshot = tmp_path / "snapshot.db"
    restore = tmp_path / "restored.db"
    await jobs.enqueue("test.old", {"message": "before snapshot"})
    backup_database(source, snapshot)
    await jobs.enqueue("test.new", {})
    with pytest.raises(FileExistsError):
        backup_database(source, snapshot)
    backup_database(snapshot, restore)
    with closing(sqlite3.connect(restore)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored.execute("SELECT kind FROM jobs").fetchall() == [("test.old",)]


async def test_status_distinguishes_due_jobs_from_scheduled_jobs_and_reports_spend(db, tmp_path):
    now = datetime.utcnow()
    await jobs.enqueue("test.due", {}, run_at=now - timedelta(minutes=2))
    await jobs.enqueue("test.later", {}, run_at=now + timedelta(days=1))
    await usage.begin_run("u1", "r1", {"search_calls": 2, "llm_calls": 3, "cost_usd": {"typical": 0.01}})
    status = database_status(tmp_path / "test.db")
    assert status["jobs_by_status"] == {"queued": 2}
    assert status["oldest_due_job_seconds"] >= 119
    assert status["provider_usage_last_24h"] == {"estimated_cost_usd": 0.01, "serper_calls": 2, "llm_calls": 3}
