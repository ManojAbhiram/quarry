import csv
import io
import logging
from typing import Optional, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.schemas.request_intake import (
    RequestIntakeCreate,
    RequestIntakeResponse,
    ConsistencyCheckResponse,
    DirectCompaniesCreate,
    ProductIntakeForm,
    StructuredICP,
    SuggestChipRequest,
    SuggestChipResponse,
)
from app.services import serper
from app.services.auth import get_current_user
from app.services.connections import bind_owner, require_connection
import app.services.request_intake_service as svc
import app.services.competitor_service as competitor_svc
import app.services.pipeline_jobs as pipeline_jobs
from app import jobs
from app.services.leads import run_pipeline_background
from app.db.requests import fail_unqueued_run, get_request_by_id
from app.db.users import get_user_serper_key
from app import usage

SERPER_KEY_REQUIRED_MSG = "Add your Serper API key in Profile to launch lead generation."

logger = logging.getLogger("app.api.request_intake")


@bind_owner
async def run_parallel_pipelines(
    request_id: str,
    pipeline_payload: dict,
    product_desc: str,
    user_id: str,
    serper_api_key: str,
) -> None:
    """Give buyers first use of the shared provider budget before optional competitor research."""
    logger.info("Starting deep research for request_id=%s", request_id)
    dimensions = pipeline_payload.get("icp_dimensions") or {}

    try:
        with serper.search_location(dimensions.get("search_country"), dimensions.get("search_language")):
            async with usage.tracked(user_id, request_id):
                await run_pipeline_background(request_id, pipeline_payload, user_id)
                saved = await get_request_by_id(request_id, user_id)
                if not saved or saved.get("status") != "Completed" or usage.budget_exhausted():
                    return
                reasons = (saved.get("result_summary") or {}).get("reason_codes") or []
                if {"provider_rate_limited", "provider_credentials", "budget_exhausted"}.intersection(reasons):
                    return
                with usage.stage("competitors"):
                    await competitor_svc.run_competitor_pipeline(request_id, product_desc, user_id)
        logger.info("Deep research completed for request_id=%s", request_id)
    except Exception as exc:
        logger.error("Deep research failed for request_id=%s: %s", request_id, type(exc).__name__)

async def _launch_durable(
    user_id: str, request_id: str, kind: str, payload: dict,
    estimate: dict,
) -> None:
    """Accept a research run after its job is persisted."""
    async with svc.pipeline_handoff(request_id, user_id):
        try:
            await usage.begin_run(user_id, request_id, estimate)
        except Exception:
            logger.exception("Could not record the initial usage estimate for request %s", request_id)
        try:
            await jobs.enqueue(kind, payload, owner_id=user_id, max_attempts=pipeline_jobs.PIPELINE_MAX_ATTEMPTS)
        except Exception as exc:
            logger.exception("Could not enqueue %s for request %s", kind, request_id)
            message = "The research queue is temporarily unavailable. Try launching again."
            try:
                await fail_unqueued_run(request_id, user_id, reason=message, reason_code="queue_unavailable")
            except Exception:
                logger.exception("Could not record the queue failure for request %s", request_id)
            raise HTTPException(status_code=503, detail=message) from exc


router = APIRouter(prefix="/requests", tags=["request-intake"])


@router.post("/analyze-source")
async def analyze_source_endpoint(
    description: Optional[str] = Form(None),
    urls: Optional[str] = Form(None),
    files: Optional[List[UploadFile]] = File(None),
    current_user: dict = Depends(get_current_user),
):
    logger.info(
        "Source analysis requested by user=%s files=%s",
        current_user.get("email"),
        [f.filename for f in files] if files else None,
    )
    async with usage.tracked(str(current_user["_id"])):
        return await svc.analyze_sources(description, files, urls)


@router.post("/suggest-chip", response_model=SuggestChipResponse)
async def suggest_chip_endpoint(
    body: SuggestChipRequest,
    current_user: dict = Depends(get_current_user),
):
    logger.info("Chip suggestion for user=%s chip_type=%s", current_user.get("email"), body.chip_type)
    async with usage.tracked(str(current_user["_id"])):
        suggestion = await svc.suggest_chip(
            chip_type=body.chip_type,
            product_name=body.product_name or "",
            product_category=body.product_category or "",
            current_description=body.current_description or "",
        )
    return SuggestChipResponse(suggestion=suggestion)


@router.post("/generate-icp", response_model=StructuredICP,
             response_model_exclude={"target_roles", "required_activity", "required_location", "required_industry", "search_country", "search_language"})
async def generate_icp_endpoint(
    body: ProductIntakeForm,
    request_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
):
    if not request_id:
        raise HTTPException(status_code=422, detail="request_id query parameter is required")
    user_id = str(current_user["_id"])
    if not await get_request_by_id(request_id, user_id):
        raise HTTPException(status_code=404, detail="Lead request not found")
    logger.info(
        "ICP generation for user=%s product=%s request_id=%s",
        current_user.get("email"), body.product_name, request_id,
    )
    async with usage.tracked(user_id):
        icp_data = await svc.generate_icp(body.model_dump(), request_id, user_id)
    # NOTE: Competitor pipeline is intentionally NOT triggered here.
    # It runs exactly once from the /launch endpoint to avoid duplicate executions.
    return StructuredICP(**icp_data)


@router.post("/check-consistency", response_model=ConsistencyCheckResponse)
async def check_consistency_endpoint(
    body: StructuredICP,
    current_user: dict = Depends(get_current_user),
):
    logger.info("ICP consistency check for user=%s", current_user.get("email"))
    async with usage.tracked(str(current_user["_id"])):
        return await svc.check_consistency(body.model_dump())


@router.post("/launch", response_model=RequestIntakeResponse, status_code=202)
async def create_request_endpoint(
    body: RequestIntakeCreate,
    draft_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
):
    logger.info(
        "Request launch for user=%s product=%s draft_id=%s",
        current_user.get("email"), body.product_intake.product_name, draft_id,
    )
    user_id = str(current_user["_id"])
    serper_api_key = await get_user_serper_key(user_id)
    if not serper_api_key:
        raise HTTPException(status_code=400, detail=SERPER_KEY_REQUIRED_MSG)
    estimate = usage.estimate_run(body.num_leads or 10, body.icp_dimensions.model_dump(), body.research_mode)
    require_connection()
    request_id = await svc.create_request(body, user_id, draft_id)

    # Build pipeline payload from the stored request doc so the pipeline has
    # ideal_lead_profile, business_type, target_location, and title.
    # Fall back to body.model_dump() if the doc is not yet readable.
    pipeline_payload = body.model_dump()
    async with svc.pipeline_handoff(request_id, user_id):
        try:
            doc = await get_request_by_id(request_id, user_id)
            if doc:
                pipeline_payload = {
                    "title": doc.get("title") or "",
                    "business_type": doc.get("business_type") or "",
                    "target_location": doc.get("target_location") or "",
                    "ideal_lead_profile": doc.get("ideal_lead_profile") or "",
                    "product_description": doc.get("product_description") or "",
                    "status": doc.get("status") or "Pending",
                    "product_intake": body.product_intake.model_dump(),
                    "icp_dimensions": body.icp_dimensions.model_dump(),
                    "num_leads": body.num_leads,
                    "research_mode": body.research_mode,
                }
        except Exception as exc:
            logger.warning("Could not fetch request doc for pipeline payload (request_id=%s): %s", request_id, exc)

    intake = body.product_intake
    product_desc = "\n".join(
        f"{label}: {value}" for label, value in (
            ("Product name", intake.product_name),
            ("Offering category", intake.product_category),
            ("Core offering", intake.one_liner),
            ("Description", intake.product_description),
        ) if value
    )

    await _launch_durable(
        user_id,
        request_id,
        pipeline_jobs.PIPELINE_RUN,
        {
            "request_id": request_id,
            "pipeline_payload": pipeline_payload,
            "product_desc": product_desc if body.research_mode == "deep" else "",
            "user_id": user_id,
        },
        estimate=estimate,
    )

    return RequestIntakeResponse(
        message="Lead request created. Discovery pipeline started in background.",
        request_id=request_id,
        status="Pending",
    )


@router.post("/parse-companies-csv")
async def parse_companies_csv_endpoint(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Parse an uploaded CSV of companies and return the list of company names/domains.

    Accepts a header row containing a 'company'/'company_name'/'name'/'domain'/'website'
    column. If no recognizable header is present, the first column of each row is used.
    """
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded CSV is empty.")
    try:
        text = raw.decode("utf-8-sig", errors="replace")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read CSV file: {exc}") from exc

    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if any((cell or "").strip() for cell in row)]
    if not rows:
        raise HTTPException(status_code=400, detail="No rows found in CSV.")

    target_keys = {"company", "company_name", "company name", "name", "domain", "website"}
    header = [(c or "").strip().lower() for c in rows[0]]
    col_idx = 0
    data_rows = rows
    if any(h in target_keys for h in header):
        for i, h in enumerate(header):
            if h in target_keys:
                col_idx = i
                break
        data_rows = rows[1:]

    companies: list[str] = []
    seen: set[str] = set()
    for row in data_rows:
        if col_idx >= len(row):
            continue
        value = (row[col_idx] or "").strip()
        key = value.lower()
        if value and key not in seen:
            seen.add(key)
            companies.append(value)

    if not companies:
        raise HTTPException(status_code=422, detail="No company names found in the CSV.")

    logger.info("Parsed %d companies from CSV for user=%s", len(companies), current_user.get("email"))
    return {"companies": companies, "total": len(companies)}


@router.post("/launch-direct", response_model=RequestIntakeResponse, status_code=202)
async def launch_direct_companies_endpoint(
    body: DirectCompaniesCreate,
    draft_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
):
    """Launch the 'direct companies → decision makers' flow.

    Persists the request (new or from a draft) and kicks off the
    direct-companies pipeline in the background.
    """
    logger.info(
        "Direct-companies launch for user=%s companies=%d draft_id=%s",
        current_user.get("email"), len(body.companies), draft_id,
    )
    user_id = str(current_user["_id"])
    serper_api_key = await get_user_serper_key(user_id)
    if not serper_api_key:
        raise HTTPException(status_code=400, detail=SERPER_KEY_REQUIRED_MSG)
    require_connection()
    estimate = usage.estimate_direct(len(body.companies), body.research_mode)
    request_id = await svc.create_direct_companies_request(body, user_id, draft_id)

    await _launch_durable(
        user_id,
        request_id,
        pipeline_jobs.PIPELINE_DIRECT,
        {
            "request_id": request_id,
            "companies": body.companies,
            "target_roles": body.target_roles,
            "research_mode": body.research_mode,
            "user_id": user_id,
        },
        estimate=estimate,
    )

    return RequestIntakeResponse(
        message="Direct companies request created. Research started in background.",
        request_id=request_id,
        status="Pending",
    )
