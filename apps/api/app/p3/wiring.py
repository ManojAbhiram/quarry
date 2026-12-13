"""Single integration surface for Phase 3: router registration, job handlers and the fallback scheduler.

main.py calls `include_routers(app, prefix)` and `start_background()` / `stop_background()` from the lifespan.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

from fastapi import FastAPI

from app.core.logger import logger
from app.outreach import deps, inbound, service
from app.p3.config import p3_settings

JOB_KINDS = {
    "outreach.send_due": "send due outreach steps (run every minute)",
    "outreach.poll_replies": "poll IMAP for replies/bounces (every 5 minutes)",
    "webhooks.deliver": "deliver pending/retrying webhooks (every minute, and enqueued on emit)",
    "signals.scan": "scan hiring/funding/tech signals (every 6 hours)",
    "searches.run": "run saved searches and send alerts (every 6 hours, after signals.scan)",
}


async def _send_due(_payload=None):
    return await service.run_due()


async def _poll(_payload=None):
    return await inbound.poll_all()


async def _deliver(_payload=None):
    from app.integrations.webhooks import deliver_pending

    return await deliver_pending()


async def _signals(_payload=None):
    from app.watch.signals import scan_all_users

    return await scan_all_users()


async def _searches(_payload=None):
    from app.watch.searches import run_all

    return await run_all()


HANDLERS = {
    "outreach.send_due": _send_due,
    "outreach.poll_replies": _poll,
    "webhooks.deliver": _deliver,
    "signals.scan": _signals,
    "searches.run": _searches,
}


def register_handlers() -> None:
    for kind, fn in HANDLERS.items():
        deps.register_handler(kind, fn)


def include_routers(app: FastAPI, prefix: str) -> None:
    from app.integrations.api import public_v1
    from app.integrations.api import router as integrations_router
    from app.outreach.api import public_router, router as outreach_router
    from app.waterfall.api import router as enrichment_router
    from app.watch.api import router as watch_router

    for r in (outreach_router, public_router, integrations_router, public_v1, watch_router, enrichment_router):
        app.include_router(r, prefix=prefix)


_task: asyncio.Task | None = None


async def _tick(kind: str, run) -> None:
    try:
        await run()
    except Exception as exc:  # noqa: BLE001 - continue the periodic loop after a failed tick
        logger.warning("Phase 3 %s tick failed (%s)", kind, type(exc).__name__)


async def _research() -> None:
    await _tick("signals.scan", _signals)
    await _tick("searches.run", _searches)


async def _retention() -> None:
    from app.compliance.retention import purge_stale_leads

    await purge_stale_leads()


async def _periodic(kind: str, interval: float, run) -> None:
    while True:
        started = time.monotonic()
        await _tick(kind, run)
        await asyncio.sleep(max(0, interval - (time.monotonic() - started)))


async def _loop() -> None:
    interval = max(5, p3_settings.scheduler_interval_seconds)
    async with asyncio.TaskGroup() as ticks:
        ticks.create_task(_periodic("outreach.send_due", interval, _send_due), name="p3-send")
        ticks.create_task(_periodic("webhooks.deliver", interval, _deliver), name="p3-delivery")
        ticks.create_task(_periodic("outreach.poll_replies", 300, _poll), name="p3-inbound")
        ticks.create_task(_periodic("watch", 6 * 3600, _research), name="p3-watch")
        ticks.create_task(_periodic("retention", 24 * 3600, _retention), name="retention")


def start_background() -> None:
    """Register job handlers and start the in-process periodic scheduler."""
    global _task
    register_handlers()
    # The durable job queue has no recurring-job support, so this in-process loop always drives the periodic handlers.
    if not p3_settings.scheduler_enabled or (_task is not None and not _task.done()):
        return
    _task = asyncio.create_task(_loop(), name="p3-scheduler")
    logger.info("Phase 3 fallback scheduler started at %s", datetime.utcnow().isoformat())


async def stop_background() -> None:
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
