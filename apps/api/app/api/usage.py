"""Cost controls: launch estimate, sample run and measured provider usage.

GET  /usage/summary     this month's runs, calls, and estimated provider cost
POST /usage/estimate    estimate calls and cost of a run from the number of leads wanted and the ICP
POST /usage/sample-run  run the first search only and return a few candidates, before committing to the full run
"""
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import usage
from app.db.models import TABLES
from app.db.users import get_user_serper_key
from app.schemas.request_intake import RequestIntakeCreate, ResearchMode
from app.services import llm, serper
from app.services.auth import get_current_user
from app.services.connections import require_connection

router = APIRouter(prefix="/usage", tags=["usage"])

SAMPLE_SIZE = 5
SAMPLES_PER_DAY = 10
SERPER_KEY_REQUIRED_MSG = "Add your Serper API key in Profile to run a sample."


@router.get("/summary")
async def summary(current_user: dict = Depends(get_current_user)):
    return await usage.get_summary(str(current_user["_id"]))


class EstimateIn(BaseModel):
    research_mode: ResearchMode = "standard"
    direct: bool = False
    num_leads: int = Field(default=10, ge=1, le=200)
    icp_dimensions: Optional[dict[str, Any]] = None


@router.post("/estimate")
async def estimate(body: EstimateIn, current_user: dict = Depends(get_current_user)):
    uid = str(current_user["_id"])
    connection = current_user.get("ai_connection") or {}
    forecast = (
        usage.estimate_direct(body.num_leads, body.research_mode)
        if body.direct else usage.estimate_run(body.num_leads, body.icp_dimensions, body.research_mode)
    )
    return forecast | {
        "monthly_remaining": (await usage.get_summary(uid))["monthly_remaining"],
        "readiness": {
            "search_key_saved": bool(await get_user_serper_key(uid)),
            "ai_model_selected": bool(connection.get("key_encrypted") and connection.get("primary_model")),
        },
    }


async def _remember_sample(user: dict, outcome: str, reason: str | None = None) -> None:
    connection_revision = (user.get("ai_connection") or {}).get("revision")

    def update(current: dict) -> dict:
        current_connection = current.get("ai_connection") or {}
        if (not connection_revision or current_connection.get("revision") != connection_revision
                or current.get("serper_api_key_encrypted") != user.get("serper_api_key_encrypted")):
            return {}
        return {"last_research_sample": {
            "connection_revision": connection_revision, "outcome": outcome, "reason": reason,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }}

    await TABLES["users"].modify(str(user["_id"]), update)


def _sample_error(exc: Exception) -> tuple[int, str, str]:
    reason = llm.discovery_failure_code(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        reason = serper.search_failure_code(exc.response)
    if reason == "budget_exhausted":
        return 429, reason, str(exc)
    if reason == "provider_rate_limited":
        return 429, reason, "A provider limited this sample. Try again when your allowance resets."
    if reason == "provider_credentials":
        return 422, reason, "The provider rejected your credentials. Review the connections in Profile."
    return 502, reason, "A provider could not complete this sample. Try again or check its status."


@router.post("/sample-run")
async def sample_run(body: RequestIntakeCreate, current_user: dict = Depends(get_current_user)):
    from app.services.request_intake_service import _build_ideal_lead_profile

    user_id = str(current_user["_id"])
    key = await get_user_serper_key(user_id)
    if not key:
        raise HTTPException(status_code=400, detail=SERPER_KEY_REQUIRED_MSG)
    require_connection()
    try:
        event_id = await usage.reserve_sample(user_id, SAMPLES_PER_DAY)
    except usage.BudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from None

    payload = {
        "title": f"{body.product_intake.product_name} Lead Request",
        "business_type": body.product_intake.product_category,
        "target_location": body.product_intake.target_geographies,
        "ideal_lead_profile": _build_ideal_lead_profile(body.product_intake, body.icp_dimensions),
        "product_description": body.product_intake.product_description,
    }
    token = serper.current_serper_key.set(key)
    try:
        try:
            with (serper.search_location(body.icp_dimensions.search_country, body.icp_dimensions.search_language),
                  usage.stage("sample")):
                async with usage.tracked(user_id, event_id=event_id, call_limits={"serper": 1, "llm": 1}):
                    queries = await llm.generate_sales_queries(payload)
                    if not queries:
                        raise HTTPException(status_code=422, detail="Could not generate search queries from this ICP. Add more detail and try again.")
                    data = await serper.fetch_leads_from_serper(queries[0])
        except HTTPException:
            await _remember_sample(current_user, "failed", "no_queries")
            raise
        except Exception as exc:  # noqa: BLE001 - provider failures are mapped to safe action, never response text
            status, reason, message = _sample_error(exc)
            await _remember_sample(current_user, "failed", reason)
            raise HTTPException(status_code=status, detail=message) from None
        await _remember_sample(current_user, "completed")
    finally:
        serper.current_serper_key.reset(token)

    def safe_link(value: str) -> bool:
        try:
            parts = urlsplit(value)
            return parts.scheme in {"https", "http"} and bool(parts.hostname)
        except ValueError:
            return False

    samples = [
        {"title": i.get("title", ""), "url": i.get("link", ""), "snippet": i.get("snippet", "")}
        for i in (data.get("organic") or [])
        if isinstance(i, dict) and isinstance(i.get("link"), str) and safe_link(i["link"])
    ][:SAMPLE_SIZE]
    full = usage.estimate_run(body.num_leads or 10, body.icp_dimensions.model_dump(), body.research_mode)
    measured = await usage.sample_usage(user_id, event_id)
    return {
        "query": queries[0],
        "queries_planned": len(queries),
        "samples": samples,
        "sample_cost_usd": measured.get("cost_usd", 0.0),
        "sample_usage": {"search_calls": measured.get("serper_calls", 0), "llm_calls": measured.get("llm_calls", 0)},
        "full_run": full,
    }
