import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import jobs, usage
from app.compliance.person_erasure import erase_person_by_email
from app.core.config import settings
from app.db import engine
from app.db.erasure import erase_user_data
from app.db.models import TABLES
from app.ops import backup_database, database_status
from app.suppression import is_suppressed


def test_operator_sql_checks_and_queries_existing_database_read_only(tmp_path):
    source = tmp_path / "quarry #1.db"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE schema_migrations (version INTEGER)")
        db.execute("INSERT INTO schema_migrations VALUES (42)")
        db.commit()

    def run(*args, path=source):
        return subprocess.run(
            [sys.executable, "-m", "app.ops", "--database", str(path), *args],
            capture_output=True,
            text=True,
        )

    result = run("check")
    assert result.returncode == 0 and result.stdout.strip() == "ok"
    result = run("sql", "SELECT version FROM schema_migrations")
    assert result.returncode == 0 and result.stdout.strip() == "(42,)"
    assert run("sql", "DELETE FROM schema_migrations").returncode != 0
    result = run("sql", "SELECT version FROM schema_migrations")
    assert result.stdout.strip() == "(42,)"
    missing = tmp_path / "missing.db"
    assert run("check", path=missing).returncode != 0
    assert not missing.exists()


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
    async with usage.tracked("u1", "r1"):
        await usage.reserve("serper")
        await usage.reserve("llm")
    status = database_status(tmp_path / "test.db")
    assert status["jobs_by_status"] == {"queued": 2}
    assert status["oldest_due_job_seconds"] >= 119
    assert status["provider_usage_last_24h"] == {
        "estimated_cost_usd": usage.cost_of(1, 1), "serper_calls": 1, "llm_calls": 1,
    }


async def test_restore_reapplies_person_and_account_erasure_before_pending_work(db, tmp_path, monkeypatch):
    uid = await TABLES["users"].insert({"email": "owner@example.com"})
    retired = await TABLES["users"].insert({"email": "retired@example.com"})
    target = "contact@example.org"
    lead = await TABLES["leads"].insert({"user_id": uid, "email": target})
    mailbox_enrollment = await TABLES["outreach_enrollments"].insert({"user_id": uid, "email": target, "status": "active"})
    hook = await TABLES["webhooks"].insert({"user_id": uid})
    delivery = await TABLES["webhook_deliveries"].insert({
        "webhook_id": hook, "status": "pending", "event": "leads.export",
        "payload": {"leads": [{"id": lead, "email": target}]},
    })
    pending = await jobs.enqueue("research.fixture", {}, owner_id=retired)
    snapshot, restore = tmp_path / "before-erasure.db", tmp_path / "isolated.db"
    backup_database(tmp_path / "test.db", snapshot)

    async def reapply_verified_actions():
        await erase_person_by_email(uid, target)
        await erase_user_data(retired)

    await reapply_verified_actions()
    backup_database(snapshot, restore)
    await engine.close_db()
    with monkeypatch.context() as temporary:
        temporary.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{restore.as_posix()}")
        await engine.connect_db()
        try:
            assert (await TABLES["leads"].get(_id=lead))["email"] == target
            assert await TABLES["jobs"].get(_id=pending)
            await reapply_verified_actions()
            assert (await TABLES["leads"].get(_id=lead))["email"] is None
            assert await is_suppressed(uid, target)
            assert await TABLES["outreach_enrollments"].get(_id=mailbox_enrollment) is None
            assert await TABLES["webhook_deliveries"].get(_id=delivery) is None
            assert await TABLES["users"].get(_id=retired) is None
            assert await TABLES["jobs"].get(_id=pending) is None
        finally:
            await engine.close_db()
