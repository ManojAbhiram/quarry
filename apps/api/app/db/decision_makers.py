from datetime import datetime
from typing import List, Optional
from collections import Counter

from app.core.discovery_quality import is_named_contact
from app.core.logger import logger
from app.db.models import TABLES, DecisionMaker, Lead
from app.provenance import build_contact_provenance

_dms = TABLES["decision_makers"]
_leads = TABLES["leads"]


async def get_decision_makers_for_lead(lead_id: str) -> List[dict]:
    return [dm for dm in await _dms.find(DecisionMaker.lead_id == lead_id) if is_named_contact(dm)]


async def get_decision_makers_for_request(request_id: str) -> List[dict]:
    """Return all decision makers across every lead in a request, with company_name attached."""
    lead_docs = await _leads.find(Lead.request_id == request_id)
    if not lead_docs:
        return []

    lead_id_to_company = {doc["_id"]: doc.get("title") or "" for doc in lead_docs}
    raw_dms = await _dms.find(DecisionMaker.lead_id.in_(list(lead_id_to_company)))

    result = []
    for dm in raw_dms:
        if not is_named_contact(dm):
            continue
        lead_id = dm.get("lead_id") or ""
        result.append({
            "id": dm["_id"],
            "lead_id": lead_id,
            "company_name": lead_id_to_company.get(lead_id, ""),
            "name": dm.get("name") or "",
            "title": dm.get("title") or "",
            "linkedin_url": dm.get("linkedin_url") or "",
            "email": dm.get("email") or "",
            "snippet": dm.get("snippet"),
            "recent_activity_summary": dm.get("recent_activity_summary"),
            "recent_posts": dm.get("recent_posts") or [],
            "email_status": dm.get("email_status"),
            "email_checked_at": dm.get("email_checked_at"),
            "email_status_reason": dm.get("email_status_reason"),
            "provenance": dm.get("provenance") or {},
        })
    return result


async def get_decision_maker_for_user(dm_id: str, user_id: str) -> Optional[dict]:
    """The decision maker `dm_id` if its lead belongs to `user_id`, else None."""
    dm = await _dms.get(_id=str(dm_id))
    if not dm or not dm.get("lead_id"):
        return None
    lead = await _leads.get(_id=dm["lead_id"])
    if not lead or str(lead.get("user_id")) != str(user_id):
        return None
    return dm


async def update_decision_maker(dm_id: str, fields: dict) -> None:
    await _dms.update(str(dm_id), fields)


async def count_decision_makers_by_lead(lead_ids: list[str]) -> dict[str, int]:
    """{lead_id: number of decision makers} for the leads that have any."""
    if not lead_ids:
        return {}
    contacts = await _dms.find(DecisionMaker.lead_id.in_(lead_ids))
    return dict(Counter(dm["lead_id"] for dm in contacts if is_named_contact(dm)))


async def insert_decision_maker_if_new(lead_id: str, dm_data: dict, fallback_source_url: str | None = None) -> None:
    if not is_named_contact(dm_data):
        return
    linkedin_url = dm_data.get("linkedin_url") or dm_data.get("url") or ""
    for existing in await get_decision_makers_for_lead(lead_id):
        if existing.get("linkedin_url") == linkedin_url:
            return
    await _dms.insert({
        "lead_id": lead_id,
        "name": dm_data.get("name") or "",
        "title": dm_data.get("title") or "",
        "linkedin_url": linkedin_url,
        "email": dm_data.get("email") or None,
        "snippet": dm_data.get("snippet") or None,
        "recent_activity_summary": dm_data.get("recent_activity_summary") or None,
        "recent_posts": dm_data.get("recent_posts") or [],
        "provenance": build_contact_provenance(dm_data, fallback_source_url, datetime.utcnow().isoformat() + "Z"),
        "created_at": datetime.utcnow(),
    })
    logger.info("Inserted decision_maker for lead %s: %s", lead_id, dm_data.get("name"))
