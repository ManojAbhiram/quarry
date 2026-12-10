"""Background job that pushes a lead list to a CRM (see app/jobs.py).

Kind `crm.push` payload: scope_id, provider, list_id, lead_ids, only_failed, user_id. The HTTP endpoint enqueues it and
returns at once; per-lead progress is written to the `crm_sync` rows as the job runs, and the UI polls the job and the
sync status.
"""
from typing import NoReturn

from app import jobs
from app.core.logger import logger
from app.crm import service
from app.teams import store as teams

CRM_PUSH = "crm.push"
CRM_PUSH_MAX_ATTEMPTS = 2


async def find_active_push(scope_id: str, provider: str, list_id: str) -> dict | None:
    """A queued or running push for the same list, so a double click joins it instead of starting a second."""
    for job in await jobs.active_jobs(CRM_PUSH):
        p = job.get("payload") or {}
        if p.get("scope_id") == scope_id and p.get("provider") == provider and p.get("list_id") == list_id:
            return job
    return None


async def enqueue_push(*, conn: dict, scope_id: str, list_id: str, lead_ids: list[str], only_failed: bool, user_id: str) -> dict:
    """Mark the leads as queued (visible to the UI straight away) and enqueue the job. Returns the job id."""
    existing = await find_active_push(scope_id, conn["provider"], list_id)
    if existing:
        return {"job_id": existing["_id"], "joined": True}
    await service.mark_queued(conn["_id"], lead_ids, only_failed=only_failed)
    job_id = await jobs.enqueue(
        CRM_PUSH,
        {"scope_id": scope_id, "provider": conn["provider"], "list_id": list_id, "lead_ids": lead_ids,
         "only_failed": only_failed, "user_id": user_id, "connection_id": conn["_id"],
         "connected_at": conn["connected_at"].isoformat() if conn.get("connected_at") else None},
        owner_id=user_id,
        max_attempts=CRM_PUSH_MAX_ATTEMPTS,
    )
    return {"job_id": job_id, "joined": False}


async def handle_crm_push(payload: dict) -> dict:
    scope_id, actor_id = payload["scope_id"], payload["user_id"]
    conn = await service.get_connection(scope_id, payload["provider"])
    lead_ids = list(payload.get("lead_ids") or [])
    connection_id = payload.get("connection_id") or (conn and conn["_id"])

    async def fail(message: str) -> NoReturn:
        await service.fail_unfinished(connection_id, lead_ids, message)
        raise jobs.PermanentJobError(message)

    if not conn or conn["_id"] != connection_id:
        await fail("The CRM connection no longer exists.")
    connected_at = conn["connected_at"].isoformat() if conn.get("connected_at") else None
    if "connected_at" in payload and payload["connected_at"] != connected_at:
        await fail("The CRM connection changed before the push ran. Queue a new push to use it.")
    org_id = None if scope_id == teams.personal_scope(actor_id) else scope_id
    if org_id:
        membership = await teams.get_membership(org_id, actor_id)
        if not membership or not teams.role_at_least(membership["role"], "member"):
            await fail("Workspace membership or role no longer permits CRM pushes")
    current_list = await service.readable_list(actor_id, org_id, payload["list_id"])
    if current_list is None:
        await fail("The list is no longer accessible in this workspace")
    current_ids = set(current_list["lead_ids"])
    removed_ids = [lead_id for lead_id in lead_ids if lead_id not in current_ids]
    lead_ids = [lead_id for lead_id in lead_ids if lead_id in current_ids]
    await service.fail_unfinished(connection_id, removed_ids, "Lead was removed from the list before the push ran")
    if not lead_ids:
        raise jobs.PermanentJobError("None of the queued leads are still on the list")
    connector = None
    try:
        connector = service.make_connector(conn)
        out = await service.push_leads(
            conn, connector, lead_ids, only_failed=bool(payload.get("only_failed")), actor_id=actor_id,
        )
    except Exception as exc:  # noqa: BLE001 - keep failed job diagnostics free of provider response data
        logger.warning("CRM push job failed (%s)", type(exc).__name__)
        message = "The CRM push did not finish. Check the connection and retry."
        await service.fail_unfinished(connection_id, lead_ids, message)
        raise jobs.PermanentJobError(message) from None
    finally:
        close = getattr(connector, "aclose", None)
        if close:
            try:
                await close()
            except Exception as exc:  # noqa: BLE001 - persist job outcome even if client cleanup fails
                logger.warning("CRM connector cleanup failed (%s)", type(exc).__name__)
    # Leads deleted since the list was built never reach push_leads; do not leave them marked queued.
    await service.fail_unfinished(connection_id, lead_ids, "Lead no longer exists")
    out["summary"]["skipped"] += len(removed_ids)
    return {"summary": out["summary"]}


def register_handlers() -> None:
    jobs.register_handler(CRM_PUSH, handle_crm_push)
