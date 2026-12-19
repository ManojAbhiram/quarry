from datetime import datetime

from fastapi import HTTPException

from app.db import engine, erasure, requests as db
from app.db.decision_makers import count_decision_makers_by_lead
from app.db.leads import count_enriched_leads_by_request
from app.db.product_intake import get_product_intakes_by_request_ids
from app.db.icp_profiles import get_icp_profiles_by_request_ids
from app.db.models import TABLES
from app.schemas.request_intake import ProductIntakeForm, StructuredICP
from app.schemas.requests import LeadRequestOut, StatsOut, request_to_out


async def create_request(user_id, org_id, body) -> dict:
    uid = str(user_id)
    doc = {
        "title": body.name,
        "description": body.description,
        "primary_goal": body.primary_goal,
        "target_team_size": body.target_team_size,
        "business_type": "",
        "target_location": "",
        "request_type": getattr(body, "request_type", None) or "icp",
        "status": "Draft",
        "user_id": uid,
        "org_id": org_id,
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(),
    }
    inserted_id = await db.create_draft_request(doc)
    return {"id": inserted_id, "status": "Draft"}


async def _save_inputs(session, request_id: str, intake: dict | None, criteria: dict | None) -> None:
    """Persist an editor snapshot in the same transaction as its draft."""
    now = datetime.utcnow()
    for table, fields, created in (
        (TABLES["product_intake"], intake, "created_at"),
        (TABLES["icp_profiles"], criteria, "generated_at"),
    ):
        if fields is None:
            continue
        values = {key: value for key, value in fields.items()
                  if key not in ("_id", "request_id", "created_at", "generated_at", "updated_at", "queries")}
        current = await table.get(request_id=request_id, session=session)
        if current:
            await table.update(current["_id"], {**values, "updated_at": now}, session=session)
        else:
            await table.insert({**values, "request_id": request_id, created: now, "updated_at": now}, session=session)


async def copy_run_to_draft(request_id: str, user_id: str, org_id: str | None) -> dict:
    """Copy inputs atomically. Leave all run results, jobs, review decisions and sharing on the source."""
    async with engine.session() as session, session.begin():
        source = await TABLES["requests"].get(_id=request_id, user_id=user_id, session=session)
        if not source:
            raise HTTPException(404, "Lead request not found")
        fields = ("title", "description", "primary_goal", "target_team_size", "business_type", "target_location",
                  "request_type", "input_companies", "target_roles", "product_description", "ideal_lead_profile",
                  "budget_target_size", "num_leads")
        now = datetime.utcnow()
        summary = source.get("result_summary") or {}
        draft_id = await TABLES["requests"].insert({
            **{key: source[key] for key in fields if key in source},
            "research_mode": source.get("research_mode") or summary.get("research_mode") or "standard",
            "status": "Draft", "user_id": user_id, "org_id": org_id, "created_at": now, "updated_at": now,
        }, session=session)
        if source.get("request_type") != "direct_companies":
            intake = await TABLES["product_intake"].get(request_id=request_id, session=session) or {}
            criteria = await TABLES["icp_profiles"].get(request_id=request_id, session=session) or {}
            intake = {key: intake[key] for key in ProductIntakeForm.model_fields if key in intake}
            criteria = {key: criteria[key] for key in StructuredICP.model_fields if key in criteria}
            if intake:
                intake["num_leads"] = source.get("num_leads") or summary.get("requested") or intake.get("num_leads") or 10
            if criteria and source.get("target_roles"):
                criteria["target_roles"] = source["target_roles"]
            await _save_inputs(session, draft_id, intake or None, criteria or None)
    return {"id": draft_id, "status": "Draft"}


async def _fetch_enrich_map(requests: list[dict]) -> dict[str, dict]:
    """Batch-fetch product_intake, icp_profiles, and leads counts for a list of request IDs."""
    intake_map: dict = {}
    icp_map: dict = {}
    counts_map: dict = {}

    if not requests:
        return {}
    request_ids = [str(doc["_id"]) for doc in requests]

    for rid, pi in (await get_product_intakes_by_request_ids(request_ids)).items():
        intake_map[rid] = {k: v for k, v in pi.items() if k not in ("_id", "request_id", "created_at", "updated_at")}

    for rid, icp in (await get_icp_profiles_by_request_ids(request_ids)).items():
        icp_map[rid] = {k: v for k, v in icp.items() if k not in ("_id", "request_id", "generated_at", "created_at", "updated_at", "queries")}

    counts_map = await count_enriched_leads_by_request(
        request_ids,
        discovery_request_ids={str(doc["_id"]) for doc in requests if doc.get("request_type") != "direct_companies"},
    )

    all_lead_ids = []
    for agg in counts_map.values():
        all_lead_ids.extend(agg.get("lead_ids", []))

    if all_lead_ids:
        dm_counts = await count_decision_makers_by_lead(all_lead_ids)

        for agg in counts_map.values():
            req_dm_count = agg.get("legacy_dm_count", 0)
            for lid in agg.get("lead_ids", []):
                req_dm_count += dm_counts.get(lid, 0)
            agg["decision_makers_count"] = req_dm_count

    result = {}
    for rid in request_ids:
        result[rid] = {
            "product_intake": intake_map.get(rid, {}),
            "icp_dimensions": icp_map.get(rid, {}),
            "leads_agg": counts_map.get(rid, {}),
        }
    return result


async def list_requests(user_id) -> list[LeadRequestOut]:
    docs = await db.list_user_requests(user_id)
    if not docs:
        return []
    enrich_map = await _fetch_enrich_map(docs)
    return [request_to_out(doc, enrich_map.get(str(doc["_id"]), {})) for doc in docs]


async def get_request_stats(user_id) -> StatsOut:
    counts = await db.get_user_request_stats(user_id)
    return StatsOut(
        total_leads=sum(counts.values()),
        pending=counts.get("Pending", 0),
        active=counts.get("Pending", 0),
        completed=counts.get("Completed", 0),
        failed=counts.get("Failed", 0),
        draft=counts.get("Draft", 0),
    )


async def delete_request(request_id: str, user_id) -> None:
    doc = await db.get_request_by_id(request_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Lead request not found")
    deleted = await erasure.erase_request(request_id)
    if not deleted:
        raise HTTPException(status_code=500, detail="Failed to delete lead request")


async def update_request(request_id: str, user_id, body) -> LeadRequestOut:
    # Serialize autosaves with run admission so a delayed update cannot change a launched run.
    async with engine.session() as session, session.begin():
        table = TABLES["requests"]
        doc = await table.get(_id=request_id, user_id=str(user_id), session=session)
        if not doc:
            raise HTTPException(status_code=404, detail="Lead request not found")
        update_fields = {"updated_at": datetime.utcnow()}
        if any(field is not None for field in (body.product_intake, body.icp_dimensions, body.research_mode)):
            if doc["status"] != "Draft":
                raise HTTPException(409, "This run has already launched. Edit a new draft instead.")
            if body.research_mode is not None:
                update_fields["research_mode"] = body.research_mode
            if body.product_intake and body.product_intake.get("product_name"):
                update_fields["title"] = f"{body.product_intake['product_name']} Lead Request"
            await _save_inputs(session, request_id, body.product_intake, body.icp_dimensions)
        # Only the pipeline can change status.
        if body.title is not None:
            update_fields["title"] = body.title
        if body.description is not None:
            update_fields["description"] = body.description
        updated_doc = await table.update(request_id, update_fields, session=session)
    enrich_map = await _fetch_enrich_map([updated_doc])
    return request_to_out(updated_doc, enrich_map.get(request_id, {}))


async def update_request_lists(request_id: str, user_id, body) -> LeadRequestOut:
    doc = await db.get_request_by_id(request_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Lead request not found")

    update_fields = {"updated_at": datetime.utcnow()}
    update_fields.update(body.model_dump(exclude_none=True))

    updated_doc = await db.update_request_fields(request_id, update_fields)
    enrich_map = await _fetch_enrich_map([updated_doc])
    return request_to_out(updated_doc, enrich_map.get(request_id, {}))
