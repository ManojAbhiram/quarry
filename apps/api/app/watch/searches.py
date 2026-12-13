"""Saved searches over a user's leads, with email + Slack alerts when new matches or signals appear."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func

from app.core.logger import logger
from app.core.security_crypto import decrypt_secret, encrypt_secret
from app.db.models import TABLES
from app.watch import signals
from app.watch.ports import ports, slack_body

_searches = TABLES["saved_searches"]
_leads = TABLES["leads"]
_users = TABLES["users"]
_deliveries = TABLES["webhook_deliveries"]

SLACK_PREFIX = "https://hooks.slack.com/"
_running: set[str] = set()


class SearchError(ValueError):
    pass


async def public(doc: dict) -> dict:
    out = {k: (v.isoformat() + "Z" if isinstance(v, datetime) else v) for k, v in doc.items()
           if k not in ("slack_webhook_enc", "seen_ids", "sent_by_channel", "last_error")}
    if doc.get("last_error"):
        out["last_error"] = "An alert channel could not deliver"
    else:
        out["last_error"] = None
    out["has_slack"] = bool(doc.get("slack_webhook_enc"))
    out["seen_count"] = len(doc.get("seen_ids") or [])
    if "channel_status" in out:
        out["channel_status"] = {ch: {k: v for k, v in meta.items() if k != "delivery_ids"}
                                 for ch, meta in out["channel_status"].items()}
        webhook = doc["channel_status"].get("webhook") or {}
        if delivery_ids := webhook.get("delivery_ids"):
            rows = await _deliveries.find(_deliveries.model.id.in_(delivery_ids))
            if not rows:
                status = "disabled"
            elif any(row["status"] == "pending" for row in rows):
                status = "retrying" if any(row.get("attempts", 0) for row in rows) else "queued"
            elif all(row["status"] == "delivered" for row in rows):
                status = "delivered"
            elif any(row["status"] == "delivered" for row in rows):
                status = "partial"
            else:
                status = "failed"
            out["channel_status"]["webhook"]["status"] = status
    return out


async def matching_leads(user_id: str, q: dict) -> list[dict]:
    model = _leads.model
    conditions = [model.user_id == user_id]
    if request_id := q.get("request_id"):
        conditions.append(model.request_id == request_id)
    text = (q.get("text") or "").strip().lower()
    min_score = float(q.get("min_score") or 0)
    if min_score:
        conditions.append(func.coalesce(model.match_score, 0) >= min_score)
    kinds = q.get("signal_kinds") or []
    sig_domains: set[str] = set()
    if kinds:
        sig_domains = {s["domain"] for s in await signals.recent_signals(user_id, days=int(q.get("signal_days") or 14))
                       if s["kind"] in kinds}
    out = []
    cursor = ""
    while rows := await _leads.find(*conditions, model.id > cursor, order_by=model.id, limit=500):
        for lead in rows:
            hay = f"{lead.get('title', '')} {lead.get('snippet', '')} {lead.get('url', '')}".lower()
            if text and text not in hay:
                continue
            if kinds and signals.domain_of(lead.get("url") or "") not in sig_domains:
                continue
            out.append(lead)
        cursor = rows[-1]["_id"]
    return out


async def save_search(user_id: str, data: dict, search_id: str | None = None) -> dict:
    name = (data.get("name") or "").strip()
    slack = data.get("slack_webhook_url")
    if slack and not slack.startswith(SLACK_PREFIX):
        raise SearchError("Slack URL must be an incoming-webhook URL (https://hooks.slack.com/...)")
    fields: dict = {}
    if name:
        fields["name"] = name
    if data.get("query") is not None:
        fields["query"] = data["query"]
    if data.get("email_alerts") is not None:
        fields["email_alerts"] = bool(data["email_alerts"])
    if slack is not None:
        fields["slack_webhook_enc"] = encrypt_secret(slack) if slack else None
    if search_id:
        if not await _searches.get(_id=search_id, user_id=user_id):
            raise LookupError("search not found")
        return await public(await _searches.update(search_id, fields))
    if not name:
        raise SearchError("name is required")
    query = fields.setdefault("query", {})
    # Seed with current matches so enabling alerts doesn't announce everything that already exists.
    seen = [m["_id"] for m in await matching_leads(user_id, query)]
    doc = {"email_alerts": True, **fields, "user_id": user_id, "seen_ids": seen, "created_at": datetime.utcnow(),
           "last_run_at": None, "last_error": None}
    doc["_id"] = await _searches.insert(doc)
    return await public(doc)


async def run_search(search: dict, now: datetime | None = None) -> dict:
    search_id = search["_id"]
    if search_id in _running:
        return {"matches": 0, "new": 0, "alerted": [], "running": True}
    _running.add(search_id)
    try:
        current = await _searches.get(_id=search_id, user_id=search["user_id"])
        if current is None:
            return {"matches": 0, "new": 0, "alerted": []}
        return await _run_search(current, now)
    finally:
        _running.discard(search_id)


async def _send_alert(channel: str, search: dict, leads: list[dict]) -> dict:
    if channel == "webhook":
        from app.integrations.webhooks import queue_deliveries

        queued = await queue_deliveries(search["user_id"], "alert.saved_search", {
            "search": search["name"], "new": len(leads), "lead_ids": [m["_id"] for m in leads[:50]],
        })
        return {"status": "queued", "delivery_ids": queued} if queued else {"status": "disabled"}
    lines = [f"- {m.get('title') or m.get('url')} ({m.get('url', '')})" for m in leads[:10]]
    text = f"{len(leads)} new match(es) for saved search '{search['name']}':\n" + "\n".join(lines)
    if len(leads) > 10:
        text += f"\n...and {len(leads) - 10} more"
    if channel == "email":
        user = await _users.get(_id=search["user_id"])
        if not user or not user.get("email"):
            raise SearchError("No alert email address")
        await ports.email.send(user["email"], f"Quarry alert: {len(leads)} new for '{search['name']}'", text)
    else:
        url = decrypt_secret(search["slack_webhook_enc"])
        status = await ports.slack.post(url, slack_body(text), {"Content-Type": "application/json"})
        if not 200 <= status < 300:
            raise SearchError(f"HTTP {status}")
    return {"status": "delivered"}


async def _run_search(search: dict, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    uid = search["user_id"]
    matches = await matching_leads(uid, search.get("query") or {})
    seen = set(search.get("seen_ids") or [])
    new = [m for m in matches if m["_id"] not in seen]
    result = {"matches": len(matches), "new": len(new), "alerted": []}
    active = {"email": search.get("email_alerts", True), "slack": bool(search.get("slack_webhook_enc")), "webhook": True}
    statuses = {ch: meta for ch, meta in (search.get("channel_status") or {}).items() if active.get(ch)}
    sent = {ch: set(ids) for ch, ids in (search.get("sent_by_channel") or {}).items() if active.get(ch)}
    failed = False
    for channel, enabled in active.items():
        if not enabled:
            continue
        complete = sent.setdefault(channel, set())
        pending = [lead for lead in new if lead["_id"] not in complete]
        if not pending:
            continue
        timestamp = now.replace(tzinfo=UTC).isoformat()
        try:
            delivery_status = await _send_alert(channel, search, pending)
        except Exception as exc:  # noqa: BLE001 - keep channel retries independent of each other
            statuses[channel] = {"status": "failed", "last_attempt_at": timestamp}
            logger.warning("Saved search %s alert failed (%s)", channel, type(exc).__name__)
            failed = True
        else:
            complete.update(m["_id"] for m in pending)
            statuses[channel] = {**delivery_status, "last_attempt_at": timestamp}
            if delivery_status["status"] == "delivered":
                result["alerted"].append(channel)
        await _searches.update(search["_id"], {
            "channel_status": statuses, "sent_by_channel": {ch: sorted(ids) for ch, ids in sent.items()},
        })

    completed = {lead["_id"] for lead in new if all(lead["_id"] in sent[ch] for ch, enabled in active.items() if enabled)}
    outstanding = {lead["_id"] for lead in new} - completed
    await _searches.update(search["_id"], {
        "last_run_at": now, "last_error": "An alert channel could not deliver" if failed else None,
        "last_new": len(new), "seen_ids": sorted(seen | completed), "channel_status": statuses,
        "sent_by_channel": {ch: sorted(ids & outstanding) for ch, ids in sent.items()},
    })
    return result


async def run_all(now: datetime | None = None) -> int:
    n = 0
    for s in await _searches.find():
        try:
            await run_search(s, now)
            n += 1
        except Exception as exc:  # noqa: BLE001 - keep checking the rest of the saved searches
            logger.warning("Saved search %s could not run (%s)", s["_id"], type(exc).__name__)
    return n
