from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import logger
from app.db import engine as _engine
from app.db.models import TABLES, Request, Job

_reqs = TABLES["requests"]
PIPELINE_RUN = "pipeline.run"
PIPELINE_DIRECT = "pipeline.direct"
PIPELINE_JOB_KINDS = (PIPELINE_RUN, PIPELINE_DIRECT)


class RunAdmissionError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


async def admit_pipeline_run(doc: dict, user_id: str, draft_id: str | None, limit: int) -> str:
    """Reserve a run slot and insert or promote the request atomically under SQLite's write lock."""
    job_request = Job.data["payload"]["request_id"].as_string()
    owner_jobs = select(job_request).where(
        Job.owner_id == user_id, Job.kind.in_(PIPELINE_JOB_KINDS)
    )
    active = owner_jobs.where(Job.status.in_(("queued", "running")))
    pending = select(Request.id).where(
        Request.user_id == user_id,
        Request.status == "Pending",
        ~owner_jobs.where(job_request == Request.id).exists(),
    )
    active_run_ids = active.union(pending).subquery()

    async with _engine.session() as session, session.begin():
        draft = await session.get(Request, draft_id) if draft_id else None
        if draft_id and (draft is None or draft.user_id != user_id):
            raise RunAdmissionError(404, "Draft request not found")
        retryable = draft and draft.status == "Failed" and (
            ((draft.data or {}).get("result_summary") or {}).get("reason_codes") == ["queue_unavailable"]
        )
        if draft and draft.status != "Draft" and not retryable:
            raise RunAdmissionError(409, "This request has already been launched.")
        count = await session.scalar(select(func.count()).select_from(active_run_ids))
        if count >= limit:
            raise RunAdmissionError(429, f"You have {limit} active runs. Wait for one to finish or cancel it.")

        updated_at = datetime.utcnow()
        if draft:
            draft.status = "Pending"
            draft.updated_at = updated_at
            draft.data = {**(draft.data or {}), **doc, "failure_reason": None, "result_summary": None}
            return draft.id
        request_id = str(uuid.uuid4())
        session.add(Request(
            id=request_id, user_id=user_id, status="Pending", created_at=updated_at, updated_at=updated_at, data=doc,
        ))
        return request_id


async def get_request_by_id(request_id: str, user_id) -> Optional[dict]:
    return await _reqs.get(_id=str(request_id), user_id=str(user_id))


async def get_request_status_doc(request_id: str, user_id) -> Optional[dict]:
    doc = await get_request_by_id(request_id, user_id)
    if doc is None:
        return None
    out = {"_id": doc["_id"], "status": doc.get("status")}
    if "queries" in doc:
        out["queries"] = doc["queries"]
    if doc.get("result_summary") is not None:
        out["result_summary"] = doc["result_summary"]
    return out


async def list_user_requests(user_id) -> list[dict]:
    return await _reqs.find(Request.user_id == str(user_id), order_by=Request.updated_at.desc())


async def get_user_request_stats(user_id) -> dict[str, int]:
    stmt = select(Request.status, func.count()).where(Request.user_id == str(user_id)).group_by(Request.status)
    async with _engine.read_session() as s, s.begin():
        return {status: count for status, count in (await s.execute(stmt)).all()}


async def create_draft_request(doc: dict) -> str:
    request_id = await _reqs.insert(doc)
    logger.info("Created draft request %s", request_id)
    return request_id


async def delete_request_by_id(request_id: str) -> bool:
    return await _reqs.delete(str(request_id))


async def update_request_fields(request_id: str, update_fields: dict) -> Optional[dict]:
    return await _reqs.update(str(request_id), update_fields)


async def replace_request(request_id: str, doc: dict) -> Optional[dict]:
    """Overwrite a request document entirely (used when a draft is promoted to a full request)."""
    return await _reqs.replace(str(request_id), doc)


# ── Functions moved from db/leads.py ─────────────────────────────────────────

async def update_request_status(
    request_id: str, status: str, time_taken: float | None = None, failure_reason: str | None = None,
    result_summary: dict | None = None,
) -> None:
    # failure_reason is only meaningful for Failed; any other status clears a previous one
    update_data = {
        "status": status,
        "updated_at": datetime.utcnow(),
        "failure_reason": failure_reason if status == "Failed" else None,
    }
    if time_taken is not None:
        update_data["time_taken"] = time_taken
    if result_summary is not None or status == "Pending":
        update_data["result_summary"] = result_summary
    await _reqs.update(str(request_id), update_data)
    logger.info("Request %s -> status=%s (time_taken=%s)", request_id, status, time_taken)


async def fail_pending_request(request_id: str, reason: str, *, reason_code: str | None = None) -> None:
    """Mark an uncompleted request as failed without overwriting terminal results."""
    async with _engine.session() as session, session.begin():
        await mark_pending_failed(session, request_id, reason, reason_code=reason_code)


async def mark_pending_failed(
    session: AsyncSession, request_id: str, reason: str, *, reason_code: str | None = None,
) -> None:
    row = await session.get(Request, request_id)
    if row is not None and row.status == "Pending":
        row.status = "Failed"
        row.updated_at = datetime.utcnow()
        row.data = {**(row.data or {}), "failure_reason": reason}
        if reason_code:
            data = row.data
            requested = data.get("num_leads") or len(data.get("companies") or [])
            row.data = {**data, "result_summary": {
                "outcome": "failed", "requested": int(requested), "accepted": 0, "needs_review": 0,
                "excluded": 0, "reason_codes": [reason_code],
            }}


async def fail_unqueued_run(
    request_id: str, user_id: str, *, reason: str = "The run could not be started. Create a new request to retry.",
    reason_code: str | None = None,
) -> None:
    async with _engine.session() as session, session.begin():
        job = await session.scalar(select(Job.id).where(
            Job.owner_id == user_id,
            Job.kind.in_(PIPELINE_JOB_KINDS),
            Job.data["payload"]["request_id"].as_string() == request_id,
        ).limit(1))
        if job is None:
            await mark_pending_failed(session, request_id, reason, reason_code=reason_code)


async def insert_complete_lead_request(request_data: dict, user_id: str) -> str:
    request_data["user_id"] = str(user_id)

    req_id = request_data.pop("id", None) or str(uuid.uuid4())
    request_data["_id"] = str(req_id)

    if "created_at" not in request_data:
        request_data["created_at"] = datetime.utcnow()
    if "status" not in request_data:
        request_data["status"] = "Pending"

    await _reqs.insert(request_data)
    logger.info("Inserted lead request %s for user %s", req_id, user_id)
    return str(req_id)


async def add_queries_to_lead_request(request_id: str, queries: list[str], *, batch: str | None = None) -> None:
    def update(doc: dict) -> dict:
        batches = doc.get("query_batches") or {}
        if batch is not None and batch in batches:
            return {}
        fields = {"queries": [*(doc.get("queries") or []), *queries]}
        if batch is not None:
            fields["query_batches"] = {**batches, batch: queries}
        return fields

    await _reqs.modify(str(request_id), update)


async def delete_user_requests(user_id) -> None:
    await _reqs.delete_where(Request.user_id == str(user_id))


async def request_exists(request_id: str) -> bool:
    return await _reqs.get(_id=str(request_id)) is not None


async def fail_orphaned_requests(exclude_ids: set[str] | None = None) -> int:
    """Mark requests still 'Pending' as Failed. Run at startup: pipelines live in this process, so after a restart
    nothing is running and every Pending request is an orphan, except those a durable job will re-run
    (`exclude_ids`). Returns how many were failed."""
    skip = exclude_ids or set()
    orphans = [d for d in await _reqs.find(Request.status == "Pending") if d["_id"] not in skip]
    for doc in orphans:
        await _reqs.update(doc["_id"], {
            "status": "Failed",
            "failure_reason": "Interrupted by a server restart. Please run it again.",
            "updated_at": datetime.utcnow(),
        })
    return len(orphans)
