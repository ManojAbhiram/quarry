from datetime import datetime
from typing import List, Optional

from sqlalchemy import func, select

from app.core.discovery_quality import is_named_contact, is_qualified_company
from app.core.logger import logger
from app.core.utils import canonical_host
from app.crm.hooks import schedule_event
from app.db import engine as _engine
from app.db.companies import get_company_by_id, upsert_company
from app.db.decision_makers import EMAIL_FIELDS, insert_decision_maker_if_new, update_buyer_posts
from app.db.lead_enrichments import upsert_lead_enrichment
from app.db.models import TABLES, Lead as LeadRow
from app.compliance.region import infer_region
from app.provenance import build_lead_provenance
from app.schemas.leads import Lead

_leads = TABLES["leads"]


async def process_and_save_standalone_leads(
    serper_data: List[dict],
    request_id: str,
    user_id: str,
) -> List[Lead]:
    logger.info("Saving %d basic standalone leads for request %s", len(serper_data), request_id)
    leads: List[Lead] = []

    for item in serper_data:
        lead = Lead(
            user_id=user_id,
            title=item.get("title", ""),
            url=item.get("url", item.get("link", "")),
            snippet=item.get("snippet", ""),
            type="standalone",
            email="",
            phone="",
            description="",
            match_score="0",
        )
        leads.append(lead)

    if leads:
        await save_leads_to_db(request_id, leads)
    return leads


async def save_leads_to_db(request_id: str, leads: List[Lead]) -> None:
    if not leads:
        return
    now = datetime.utcnow()
    saved = 0
    try:
        for lead in leads:
            d = lead.model_dump(by_alias=True, exclude_none=True)
            url = d.get("url") or ""
            if await _leads.get(request_id=request_id, url=url):
                continue
            await _leads.insert({
                "request_id": request_id,
                "user_id": d.get("user_id", ""),
                "title": d.get("title", ""),
                "url": url,
                "email": d.get("email") or None,
                "phone": d.get("phone") or None,
                "snippet": d.get("snippet") or None,
                "match_score": 0.0,
                "lead_type": "standalone",
                "enrichment_status": "pending",
                "created_at": now,
                "updated_at": now,
            })
            saved += 1
        logger.info("Saved %d standalone leads to leads table for request %s", saved, request_id)
    except Exception as e:
        logger.error("Failed to save leads to database: %s", e)
        raise


async def save_enriched_leads_to_db(
    request_id: str,
    user_id: str,
    enriched: List[dict],
) -> None:
    if not enriched:
        return
    now = datetime.utcnow()
    from app.suppression import load_matcher  # local import: suppression imports the models

    suppressed = await load_matcher(user_id)

    for item in enriched:
        lead_url = item.get("source_url") or item.get("website") or item.get("url") or ""

        lead_id: str | None = None
        try:
            match_score_raw = item.get("match_score", 0)
            try:
                match_score_float = float(str(match_score_raw).split("/")[0])
            except (ValueError, TypeError):
                match_score_float = 0.0

            region = infer_region(
                lead_url, location=item.get("location") or item.get("headquarters"), email=item.get("contact_email")
            )
            lead_doc = {
                "request_id": request_id,
                "user_id": user_id,
                "title": item.get("company_name") or item.get("title") or "",
                "url": lead_url,
                "email": item.get("contact_email") or None,
                "phone": item.get("contact_phone") or None,
                "match_score": match_score_float,
                "qualification_status": item.get("qualification_status"),
                "qualification_reason": item.get("qualification_reason"),
                "company_origin": item.get("company_origin"),
                "lead_type": "enriched",
                "enrichment_status": "enriched",
                "snippet": item.get("buying_signals") or item.get("description") or None,
                "email_verified": item.get("email_verified"),
                "email_confidence": item.get("email_confidence"),
                "email_verify_method": item.get("email_verify_method"),
                "email_verify_reason": item.get("email_verify_reason"),
                "enrichment_failed": bool(item.get("enrichment_failed")),
                "enrichment_failure_reason": (
                    item.get("enrichment_failure_reason") if item.get("enrichment_failed") else None
                ),
                "email_status": item.get("email_status"),
                "email_checked_at": item.get("email_checked_at"),
                "email_catch_all": item.get("email_catch_all"),
                "provenance": build_lead_provenance(item, now.isoformat() + "Z"),
                "region": region["region"],
                "region_note": region["note"],
                "updated_at": now,
            }
            if "_input_index" in item:
                lead_doc["input_index"] = item["_input_index"]
            existing_lead = await _leads.get(request_id=request_id, url=lead_url)
            if existing_lead:
                lead_id = existing_lead["_id"]
                await _leads.update(lead_id, lead_doc)
            else:
                lead_id = await _leads.insert({**lead_doc, "created_at": now})
                if item.get("qualification_status") != "needs_review":
                    schedule_event(user_id, "lead.created", {"lead": {"id": lead_id, "title": lead_doc["title"], "url": lead_url, "email": lead_doc.get("email"), "match_score": match_score_float}})
        except Exception as exc:
            logger.warning("Failed to upsert lead (url=%s) to leads table: %s", lead_url, exc)

        company_id: str | None = None
        persisted = bool(lead_id)
        try:
            # upsert_company dedupes by canonical domain: exactly one company record per domain across requests.
            if item.get("qualification_status") != "needs_review" and item.get("company_origin") != "provided":
                company_id = await upsert_company(item)
            if company_id:
                logger.info("Company dedup check: domain resolved to company_id=%s for url=%s", company_id, lead_url)
        except Exception as exc:
            persisted = False
            logger.warning("Failed to upsert company for lead url=%s: %s", lead_url, exc)

        if lead_id:
            try:
                await upsert_lead_enrichment(lead_id, company_id, item)
            except Exception as exc:
                persisted = False
                logger.warning("Failed to upsert lead_enrichment for lead %s: %s", lead_id, exc)

            contacts = item.get("decision_makers") or []
            if item.get("_update_posts_only"):
                await update_buyer_posts(lead_id, contacts)
                contacts = []
            for dm in contacts:
                if suppressed.matches(dm.get("email")):
                    continue  # never re-collect a person who was erased or opted out
                try:
                    await insert_decision_maker_if_new(lead_id, dm, fallback_source_url=lead_url)
                except Exception as exc:
                    persisted = False
                    logger.warning("Failed to insert decision_maker for lead %s: %s", lead_id, exc)

            # Advance the checkpoint only after the stage's records have been saved.
            if persisted and "_completed_stages" in item:
                await _leads.update(lead_id, {"completed_stages": item["_completed_stages"]})
        if not persisted and "_completed_stages" in item:
            raise RuntimeError("Could not persist the research checkpoint")

    logger.info("Saved %d enriched leads for request %s", len(enriched), request_id)


async def get_lead_for_user(lead_id: str, user_id: str) -> Optional[dict]:
    return await _leads.get(_id=str(lead_id), user_id=str(user_id))


async def get_leads_by_ids(lead_ids: list[str], user_id: str | None = None) -> list[dict]:
    """Fetch leads by id (unknown ids are skipped; order is not guaranteed).

    Pass `user_id` to return only that user's leads: callers acting for a user must always do so.
    """
    if not lead_ids:
        return []
    where = [LeadRow.id.in_([str(i) for i in lead_ids])]
    if user_id is not None:
        where.append(LeadRow.user_id == str(user_id))
    return await _leads.find(*where)


async def update_lead_fields(lead_id: str, fields: dict) -> Optional[dict]:
    return await _leads.update(str(lead_id), fields)


async def count_leads_for_request(request_id: str) -> int:
    stmt = select(func.count()).select_from(LeadRow).where(LeadRow.request_id == request_id)
    async with _engine.read_session() as s, s.begin():
        return (await s.execute(stmt)).scalar_one()


async def get_pipeline_dispositions(request_id: str, user_id: str) -> dict[str, str]:
    """Return the owner's saved company dispositions for a resumable run."""
    rows = await _leads.find(LeadRow.request_id == request_id, LeadRow.user_id == user_id)
    return {
        host: row["qualification_status"]
        for row in rows
        if row.get("qualification_status") and (host := canonical_host(row.get("url")))
    }


async def load_pipeline_companies(request_id: str, user_id: str) -> list[dict]:
    """Resume from the owner's saved rows without duplicating contact data in the job payload."""
    rows = await _leads.find(LeadRow.request_id == request_id, LeadRow.user_id == user_id)
    if not rows:
        return []
    by_id = {row["_id"]: row for row in rows}
    result = []
    for lead in await get_normalized_leads_for_request(request_id):
        row = by_id.get(lead["_id"])
        if not row or not row.get("qualification_status") or row.get("rejected_at"):
            continue
        result.append({
            **lead,
            "source_url": lead["url"], "website": lead["url"],
            "contact_email": lead["email"], "contact_phone": lead["phone"],
            "email_verify_method": row.get("email_verify_method"), "email_verify_reason": row.get("email_verify_reason"),
            "email_catch_all": row.get("email_catch_all"),
            "_completed_stages": row.get("completed_stages") or [],
            **({"_input_index": row["input_index"]} if "input_index" in row else {}),
        })
    return result


async def count_enriched_leads_by_request(
    request_ids: list[str], *, discovery_request_ids: set[str] | None = None,
) -> dict[str, dict]:
    """
    Per request id (only those with enriched leads): {count, avg_score, companies, lead_ids, legacy_dm_count}.
    `legacy_dm_count` counts decision makers embedded in old-style lead documents.
    """
    if not request_ids:
        return {}
    rows = await _leads.find(LeadRow.request_id.in_(request_ids), LeadRow.enrichment_status == "enriched")
    out: dict[str, dict] = {}
    for row in rows:
        if discovery_request_ids and row["request_id"] in discovery_request_ids and not is_qualified_company(row):
            continue
        agg = out.setdefault(
            row["request_id"],
            {"count": 0, "scores": [], "companies": [], "lead_ids": [], "legacy_dm_count": 0},
        )
        agg["count"] += 1
        if row.get("match_score") is not None:
            agg["scores"].append(row["match_score"])
        title = row.get("title")
        if title is not None and title not in agg["companies"]:
            agg["companies"].append(title)
        agg["lead_ids"].append(row["_id"])
        agg["legacy_dm_count"] += sum(is_named_contact(dm) for dm in row.get("decision_makers") or [])
    for agg in out.values():
        scores = agg.pop("scores")
        agg["avg_score"] = sum(scores) / len(scores) if scores else None
    return out


async def get_normalized_leads_for_request(
    request_id: str, *, qualified_only: bool = False, include_review: bool = False,
) -> list[dict]:
    """
    Fetch normalized leads joined with enrichment, company, and decision-maker data.
    Returns an empty list if no normalized leads exist (caller should fall back to embedded).
    """
    from app.db.lead_enrichments import get_enrichment_for_lead
    from app.db.decision_makers import get_decision_makers_for_lead

    raw_leads = await _leads.find(
        LeadRow.request_id == request_id,
        LeadRow.enrichment_status == "enriched",
        order_by=LeadRow.match_score.desc(),
    )

    if not raw_leads:
        return []

    combined = []
    for nl in raw_leads:
        is_review = nl.get("qualification_status") == "needs_review"
        if qualified_only and not (is_qualified_company(nl) or (include_review and is_review)):
            continue
        lead_id = nl["_id"]
        enrichment = await get_enrichment_for_lead(lead_id)
        company_doc: dict = {}
        if enrichment and enrichment.get("company_id"):
            company_doc = await get_company_by_id(enrichment["company_id"]) or {}

        raw_dms = await get_decision_makers_for_lead(lead_id)
        dms = [
            {
                "name": d.get("name"),
                "title": d.get("title"),
                "linkedin_url": d.get("linkedin_url"),
                "email": d.get("email"),
                "snippet": d.get("snippet"),
                "recent_activity_summary": d.get("recent_activity_summary"),
                "recent_posts": d.get("recent_posts") or [],
                "id": d.get("_id"),
                **{field: d.get(field) for field in EMAIL_FIELDS},
                "provenance": d.get("provenance") or {},
            }
            for d in raw_dms
        ]

        score = nl.get("match_score")
        facts = (enrichment or {}).get("company_facts")
        region = (
            {"region": nl.get("region"), "note": nl.get("region_note")}
            if nl.get("region")
            else infer_region(nl.get("url"), location=company_doc.get("headquarters"))
        )
        combined.append({
            "id": lead_id,
            "_id": lead_id,
            "user_id": nl.get("user_id"),
            "title": nl.get("title"),
            "url": nl.get("url"),
            "email": nl.get("email"),
            "phone": nl.get("phone"),
            "email_verified": nl.get("email_verified"),
            "email_confidence": nl.get("email_confidence"),
            "enrichment_failed": bool(nl.get("enrichment_failed")),
            "enrichment_failure_reason": nl.get("enrichment_failure_reason"),
            "email_status": nl.get("email_status"),
            "email_checked_at": nl.get("email_checked_at"),
            "email_status_reason": nl.get("email_status_reason") or nl.get("email_verify_reason"),
            "provenance": nl.get("provenance") or {},
            "region": region.get("region"),
            "region_note": region.get("note"),
            "rejected_at": nl.get("rejected_at"),
            "match_score": None if nl.get("company_origin") == "provided" or is_review else str(score if score is not None else "0"),
            **{field: nl[field] for field in ("qualification_status", "qualification_reason", "company_origin")
               if nl.get(field) is not None},
            "snippet": nl.get("snippet"),
            "type": nl.get("lead_type", "enriched"),
            "company_name": (facts if facts is not None else company_doc).get("company_name") or nl.get("title"),
            "industry": (facts if facts is not None else company_doc).get("industry"),
            "location": facts.get("location") if facts is not None else company_doc.get("headquarters"),
            "employee_size_estimate": (facts if facts is not None else company_doc).get("employee_size_estimate"),
            "funding_stage": company_doc.get("funding_stage"),
            "founded_year": (facts if facts is not None else company_doc).get("founded_year"),
            "linkedin_url": (facts if facts is not None else company_doc).get("linkedin_url"),
            "x_url": company_doc.get("x_url"),
            "facebook_url": company_doc.get("facebook_url"),
            "growth": company_doc.get("growth"),
            "tech_stack": company_doc.get("tech_stack") or [],
            "infrastructure": company_doc.get("infrastructure") or {},
            "contact_name": enrichment.get("contact_name") if enrichment else None,
            "contact_title": enrichment.get("contact_title") if enrichment else None,
            "buying_signals": enrichment.get("buying_signals") if enrichment else None,
            "match_explanation": enrichment.get("match_explanation") if enrichment else None,
            "signals": enrichment.get("signals") if enrichment else [],
            "decision_makers": dms,
            **({"people_status": (
                "found" if dms else "no_match" if "people" in nl["completed_stages"] else "incomplete"
            )} if "completed_stages" in nl else {}),
            "intent_score": nl.get("intent_score"),
            "intent_band": nl.get("intent_band"),
            "band_emoji": nl.get("band_emoji"),
            "band_action": nl.get("band_action"),
            "intent_signals": nl.get("intent_signals") or [],
            "intent_summary": nl.get("intent_summary"),
            "score_breakdown": nl.get("score_breakdown") or {},
            "pillar_details": nl.get("pillar_details") or {},
            "total_signals": nl.get("total_signals", 0),
            "intent_score_updated_at": nl.get("intent_score_updated_at"),
            "signal_timeline": nl.get("signal_timeline") or [],
            "serper_queries_used": nl.get("serper_queries_used", 0),
        })

    # A high, unverified model score must not displace qualified companies.
    return sorted(combined, key=lambda row: row.get("qualification_status") == "needs_review")
