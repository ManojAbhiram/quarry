from datetime import datetime
from typing import List, Optional
from collections import Counter

from app.core.discovery_quality import is_named_contact
from app.core.logger import logger
from app.db import engine as db_engine
from app.db.models import TABLES, DecisionMaker, Lead
from app.provenance import build_contact_provenance
from app.suppression import load_matcher

_dms = TABLES["decision_makers"]
_leads = TABLES["leads"]
EMAIL_FIELDS = (
    'email_type', 'email_source', 'email_source_url', 'email_observed_at', 'email_status', 'email_checked_at',
    'email_status_reason', 'email_verified_address', 'email_catch_all', 'email_verified', 'email_confidence',
    'email_verify_method', 'email_verify_reason', 'email_finder_confidence',
)


async def get_decision_makers_for_lead(lead_id: str) -> List[dict]:
    return [dm for dm in await _dms.find(DecisionMaker.lead_id == lead_id) if is_named_contact(dm)]


async def update_buyer_posts(lead_id: str, contacts: list[dict]) -> None:
    """Only attach activity to an existing profile. Never recreate an erased buyer or replace email evidence."""
    posts = {
        dm["linkedin_url"]: dm for dm in contacts
        if dm.get("linkedin_url") and (dm.get("recent_posts") or dm.get("recent_activity_summary"))
    }
    if not posts:
        return
    for current in await get_decision_makers_for_lead(lead_id):
        dm = posts.get(current.get("linkedin_url"))
        if dm and dm.get("name") == current.get("name"):
            await _dms.update(current["_id"], {
                "recent_activity_summary": dm.get("recent_activity_summary"),
                "recent_posts": dm.get("recent_posts") or [],
            })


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
            **{field: dm.get(field) for field in EMAIL_FIELDS},
            "provenance": dm.get("provenance") or {},
        })
    return result


async def get_decision_maker_for_user(dm_id: str, user_id: str, *, session=None) -> Optional[dict]:
    """The decision maker `dm_id` if its lead belongs to `user_id`, else None."""
    dm = await _dms.get(_id=str(dm_id), session=session)
    if not dm or not dm.get("lead_id"):
        return None
    lead = await _leads.get(_id=dm["lead_id"], user_id=str(user_id), session=session)
    if not lead or str(lead.get("user_id")) != str(user_id):
        return None
    return dm


async def update_decision_maker(dm_id: str, fields: dict) -> None:
    def update(current):
        if 'email' not in fields or current.get('email') == fields['email']:
            return fields
        provenance = {key: value for key, value in (current.get('provenance') or {}).items() if key != 'email'}
        return {**dict.fromkeys(EMAIL_FIELDS), 'provenance': provenance, **fields}

    await _dms.modify(str(dm_id), update)


async def save_email_evidence(user_id: str, snapshot: dict, email: str, fields: dict, *, lead_url: str | None = None) -> str:
    """Apply evidence for the sampled contact and address under the suppression and erasure write lock."""
    async with db_engine.session() as session, session.begin():
        lead = await _leads.get(_id=snapshot['lead_id'], user_id=user_id, session=session)
        row = await _dms.get(_id=snapshot['_id'], lead_id=snapshot['lead_id'], session=session)
        if not lead or not row or (lead_url is not None and (lead.get('url') or '') != lead_url):
            return 'contact_changed'
        if any(row.get(field) != snapshot.get(field) for field in ('name', 'title', 'linkedin_url', 'email', 'email_checked_at')):
            return 'contact_changed'
        matcher = await load_matcher(user_id, session=session)
        if matcher.matches(email) or matcher.matches(lead.get('url')):
            return 'suppressed'
        await _dms.update(row['_id'], fields, session=session)
    return 'saved'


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
        if linkedin_url and existing.get("linkedin_url") == linkedin_url:
            return
        if not linkedin_url and (existing.get("name") or "").casefold() == dm_data["name"].casefold():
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
