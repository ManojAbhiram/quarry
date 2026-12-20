"""
Lead generation pipeline — end-to-end flow:

  1.  Generate search queries from the ICP context (Groq)
  2.  Store queries on the request
  3.  Search Google via Serper API for each query
  4.  Deduplicate discovered URLs
  5.  Classify URLs: standalone (company site) vs directory (aggregator/list)
  6.  Expand directory pages -> extract nested company URLs
  7.  Re-classify expanded URLs, merge into standalone list
  8.  For each standalone URL:
        a. Fetch homepage + discover /contact /about /team sub-pages
        b. Extract structured lead data via Groq (email, phone, company, …)
  9.  Save all enriched leads to the database
  10. Mark the request as Completed (or Failed on error)
"""
import asyncio
from app.services.connections import bind_owner, require_connection, ConnectionRequired
import time
import re

import httpx

from app.core.config import settings
from app.core.discovery_quality import is_decision_maker_title, is_named_contact, is_non_company_page, is_qualified_company, required_criterion_reason
from app.core.logger import logger
from app.core.utils import (
    clean_company_name,
    canonical_host,
    canonical_website,
    extract_seller_name,
    deduplicate_list_case_insensitive,
    parse_employee_range,
    ranges_overlap,
)
from app.db.leads import (
    count_enriched_leads_by_request,
    get_normalized_leads_for_request,
    get_pipeline_dispositions,
    load_pipeline_companies,
    save_enriched_leads_to_db,
)
from app.db.requests import (
    add_queries_to_lead_request,
    fail_pending_request,
    get_request_by_id,
    request_exists,
    update_request_status,
)
from app.services.llm import (
    extract_leads_from_pages,
    discovery_failure_code,
    LLMCompletionError,
    generate_sales_queries,
    normalize_lead_request_payload,
    process_serper_results_batch,
    extract_explicit_decision_maker_roles_from_icp,
    extract_target_outreach_roles,
    extract_decision_makers_from_serper,
    official_profile_buyers,
    summarize_linkedin_posts_from_serper,
)
from app.services.email_verification import verify_emails_batch
from app.verification import VerifierConfig
from app import usage
from app.verification.service import current_verifier
from app.services.scraper import scrape_directory_links, scrape_url_with_discovery
from app.services.serper import fetch_leads_from_serper, search_failure_code, search_location
from app.services.tech_stack import detect_infrastructure_profile_parallel

# Limit how many _resolve_company() calls run concurrently so that a large
# batch of companies does not fire hundreds of Serper requests simultaneously
# and trigger 429 rate-limit errors.
_RESOLVE_SEM = asyncio.Semaphore(10)

async def _attach_tech_stacks_to_leads(leads: list[dict]) -> list[dict]:
    """
    Detect and attach technology stacks and infrastructure profiles to leads in parallel.
    
    Extracts company URLs from leads, detects tech/infra profiles in parallel,
    and attaches them to each lead.
    
    Args:
        leads: List of enriched leads with 'website' or 'source_url' field
        
    Returns:
        List of leads with 'tech_stack' and 'infrastructure' fields added
    """
    logger.info("Attaching tech stacks and infrastructure profiles to leads...")    
    if not leads:
        logger.info("No leads to attach tech stacks to")
        return leads
    logger.info("Inside the _attach_tech_stacks_to_leads function with %d leads", len(leads))
    # Extract all company URLs
    url_to_lead_idx = {}
    urls = []
    for idx, lead in enumerate(leads):
        url = lead.get("website") or lead.get("source_url") or ""
        if url:
            urls.append(url)
            url_to_lead_idx[url] = idx
    
    if not urls:
        logger.warning("No URLs found in leads to detect tech stacks")
        return leads
    
    logger.info("Detecting tech stacks/infra for %d leads in parallel...", len(urls))
    
    try:
        # Detect profiles for all URLs in parallel (8 second timeout per URL for better reliability)
        profiles = await detect_infrastructure_profile_parallel(urls, timeout=8)
        
        # Attach tech stacks and infrastructure profiles to leads
        attached_count = 0
        for url, profile in profiles.items():
            if url in url_to_lead_idx:
                idx = url_to_lead_idx[url]
                tech_list = profile.get("technologies") or []
                infra_dict = profile.get("infrastructure") or {}
                
                # Fetch existing tech stack (possibly extracted by LLM)
                existing_tech = leads[idx].get("tech_stack") or []
                if isinstance(existing_tech, str):
                    existing_tech = [t.strip() for t in existing_tech.split(",") if t.strip()]
                elif not isinstance(existing_tech, list):
                    existing_tech = []
                
                leads[idx]["tech_stack"] = deduplicate_list_case_insensitive(list(existing_tech) + list(tech_list))
                if profile.get("tech_provenance"):
                    leads[idx]["tech_provenance"] = profile.get("tech_provenance")
                if profile.get("careers"):
                    leads[idx]["careers_tech_signals"] = profile.get("careers")
                
                existing_infra = leads[idx].get("infrastructure") or {}
                if not isinstance(existing_infra, dict):
                    existing_infra = {}
                
                merged_infra = dict(existing_infra)
                for cat, items in infra_dict.items():
                    merged_infra[cat] = deduplicate_list_case_insensitive(list(merged_infra.get(cat) or []) + list(items))
                
                leads[idx]["infrastructure"] = merged_infra
                attached_count += 1
                logger.info("Attached/Merged tech & infra to lead for %s", url)
        
        logger.info("Successfully attached/merged tech stacks/infra to %d leads", attached_count)
    
    except Exception as e:
        logger.warning("Error detecting/merging tech stacks & infra: %s", e, exc_info=True)
        for lead in leads:
            lead["_stage_failed"] = True
    
    # Ensure all leads have tech_stack and infrastructure fields
    for lead in leads:
        if "tech_stack" not in lead:
            lead["tech_stack"] = []
        if "infrastructure" not in lead:
            lead["infrastructure"] = {}
    
    logger.info("Tech stack/infra attachment complete.")
    return leads


def _deduplicate_urls(results: list[dict]) -> list[dict]:
    # Known platform domains that pollute query results and should never be scraped/treated as leads
    restricted_domains = [
        "linkedin.com", "facebook.com", "twitter.com", "x.com", "instagram.com", 
        "youtube.com", "pinterest.com", "reddit.com",
        "indeed.", "glassdoor.", "simplyhired.com", "ziprecruiter.com", 
        "upwork.com", "fiverr.com", "freelancer.com", "naukri.com", "monster.com", "foundit.in",
        "zoominfo.com", "crunchbase.com", "apollo.io", "lusha.com", 
        "pitchbook.com", "cbinsights.com", "tracxn.com", "wikipedia.org", 
        "medium.com", "github.com", "gitlab.com", "stackoverflow.com", "google.",
        # Support/docs/knowledgebase subdomains that never contain company profile info
        "knowledgebase.", "support.", "help.", "docs.", "status.", "community.",
        "forum.", "forums.", "kb.", "faq.", "helpdesk.", "servicedesk.",
        # App-store / listing pages that describe products, not the lead company
        "g2.com", "capterra.com", "trustradius.com", "getapp.com", "softwareadvice.com",
        "producthunt.com", "alternativeto.net",
    ]

    seen: set[str] = set()
    unique: list[dict] = []
    for item in results:
        url = item.get("url") or item.get("link") or ""
        if url and not is_non_company_page(url):
            host = canonical_host(url)
            # A trailing dot denotes a host label such as "support" or "google".
            # A complete platform domain must match at a label boundary.
            if not host or any(
                (f".{domain}" in f".{host}" if domain.endswith(".") else host == domain or host.endswith(f".{domain}"))
                for domain in restricted_domains
            ):
                continue
                
            # Normalize URL to prevent duplicates (www, http/https, trailing slashes)
            norm_url = url.lower().strip()
            norm_url = re.sub(r"^https?://", "", norm_url)
            norm_url = re.sub(r"^www\.", "", norm_url)
            norm_url = norm_url.split("?")[0].split("#")[0]
            norm_url = norm_url.rstrip("/")
            if norm_url not in seen:
                seen.add(norm_url)
                item["url"] = url  # keep original URL
                unique.append(item)
    return unique


def _is_seller_or_junk_lead(lead: dict, seller_names: set[str]) -> bool:
    """
    Returns True if the lead should be excluded because it is:
    - The seller's own company (by company_name or source_url)
    - Scraped from a junk/non-profile URL (support portal, knowledgebase, etc.)
    """
    # Check if company_name matches any seller name
    company = (lead.get("company_name") or "").lower().strip()
    if company and seller_names:
        for name in seller_names:
            if name and (name in company or company in name):
                logger.info("Excluding self-match lead: company_name '%s' matches seller '%s'", company, name)
                return True

    # Check page/source URL against junk patterns (support/help/etc.)
    url = (lead.get("page_url") or lead.get("source_url") or "").lower()
    junk_url_patterns = [
        "knowledgebase.", "support.", "/contactsupport", "/support",
        "help.", "/help", "docs.", "status.", "community.", "forum",
        "/faq", "helpdesk.", "kb.",
    ]
    if any(pat in url for pat in junk_url_patterns):
        logger.info("Excluding junk-source lead: source_url '%s' matches junk pattern", url)
        return True

    return False


# ── Pipeline stages ───────────────────────────────────────────────────────────

async def _generate_and_store_queries(request_id: str, payload: dict) -> list[str]:
    batch = "additional" if payload.get("_extra_queries_round") else "initial"
    request = await get_request_by_id(request_id, str(payload.get("user_id", "")))
    if request and (saved_queries := (request.get("query_batches") or {}).get(batch)):
        return saved_queries
    queries = [
        query for query in await generate_sales_queries(payload)
        if not re.search(r"(?<![\w-])(?:filetype|ext)\s*:", query, re.I)
    ]
    if not queries:
        logger.warning("No queries generated for request %s", request_id)
        return []
    await add_queries_to_lead_request(request_id, queries, batch=batch)
    logger.info("Stored %d queries for request %s", len(queries), request_id)
    return queries


_RUN_FAILURE_MESSAGES = {
    "provider_rate_limited": "A research provider reached its rate limit or credit quota. Check your credits and try again.",
    "provider_credentials": "A research provider rejected the account credentials. Check your AI and Serper connections in Profile.",
    "provider_unavailable": "A research provider could not complete a required step. Try again later.",
    "unsupported_model_settings": "The AI provider rejected the selected model or its settings. Check the model in Profile.",
    "invalid_model_output": "The AI provider returned an unexpected result. Check your selected model and try the run again.",
    "budget_exhausted": "The run reached its provider budget.",
}


async def _fetch_all_serper_results(queries: list[str]) -> tuple[list[dict], list[str]]:
    """Run Serper queries concurrently and keep each failure independently of successful rows."""
    async def _one(query: str) -> tuple[list[dict], str | None]:
        try:
            data = await fetch_leads_from_serper(query)
            items = [
                {"title": i.get("title", ""), "url": i.get("link", ""), "snippet": i.get("snippet", "")}
                for i in data.get("organic", [])
            ]
            return items, None
        except httpx.HTTPStatusError as exc:
            return [], search_failure_code(exc.response)
        except Exception as exc:
            return [], discovery_failure_code(exc)

    batches = await asyncio.gather(*(_one(q) for q in queries))
    return [item for batch, _ in batches for item in batch], [code for _, code in batches if code]


async def _expand_directories(directory_items: list[dict]) -> list[dict]:
    """
    For each directory URL, run scrape_directory_links in a thread (it is sync),
    then return expanded items as standalone candidates.
    """
    expanded: list[dict] = []
    loop = asyncio.get_running_loop()

    async def process_dir(item):
        url = item.get("url", "")
        if not url:
            return []
        # Skip high anti-bot domains that always fail with 403.
        # Note: crunchbase, zoominfo, pitchbook are already blocked upstream in
        # _deduplicate_urls so they never reach here. This list covers social/job
        # domains that may slip through as "directory" type from the classifier.
        forbidden_domains = [
            "indeed.", "glassdoor.", "linkedin.com", "upwork.com",
            "fiverr.com", "google.", "youtube.com",
            "facebook.com", "twitter.com", "x.com",
            "naukri.com", "monster.com",
        ]
        if any(d in url.lower() for d in forbidden_domains):
            logger.info("Skipping forbidden/anti-bot directory domain: %s", url)
            return []
        try:
            nested_links = await loop.run_in_executor(None, scrape_directory_links, url)
            logger.info("Directory %s -> %d nested links", url, len(nested_links))
            return [{"url": link, "title": "", "snippet": "", "from_directory": url} for link in nested_links]
        except Exception as exc:
            logger.warning("Directory scrape failed for %s: %s", url, exc)
            return []

    # Fetch all directories concurrently
    results = await asyncio.gather(*(process_dir(item) for item in directory_items))
    for res in results:
        expanded.extend(res)
        
    return expanded


async def _fetch_company_linkedin_fallback(company_name: str) -> str | None:
    """
    Search Google for the company's official LinkedIn page if it was not found on their site.
    """
    if not company_name:
        return None
    cleaned = clean_company_name(company_name)
    if not cleaned:
        return None

    query = f'site:linkedin.com/company/ "{cleaned}"'
    try:
        data = await fetch_leads_from_serper(query)
        for item in data.get("organic", []):
            link = item.get("link") or item.get("url") or ""
            if "linkedin.com/company/" in link.lower():
                return link
    except usage.BudgetExceeded:
        raise
    except Exception:
        logger.warning("Optional LinkedIn lookup failed")
    return None


async def _attach_linkedin_to_supplied_companies(leads: list[dict]) -> None:
    results = await asyncio.gather(
        *(_fetch_company_linkedin_fallback(lead["company_name"]) for lead in leads), return_exceptions=True,
    )
    for lead, result in zip(leads, results, strict=True):
        if isinstance(result, str):
            lead["linkedin_url"] = result
        elif isinstance(result, asyncio.CancelledError):
            raise result
        elif isinstance(result, Exception):
            lead["_stage_failed"] = True


async def _fetch_company_website_fallback(company_name: str) -> str | None:
    """
    Search Google for the company's official website if it was missing from the scraper extraction.
    """
    from app.core.company_evidence import names_match, site_identity

    if not company_name:
        return None
    cleaned = clean_company_name(company_name)
    if not cleaned:
        return None

    query = f'"{cleaned}"'
    try:
        data = await fetch_leads_from_serper(query)
        # Deduplicate using the restricted domain rules to ensure a high-quality link
        unique_results = _deduplicate_urls(data.get("organic", []))
        candidates = list(dict.fromkeys(canonical_website(item["url"]) for item in unique_results))
        for website in candidates[:3]:
            async with asyncio.timeout(usage.remaining_seconds()):
                _, data = await scrape_url_with_discovery(website, evidence=True, homepage_only=True)
            for page in data.get("evidence_pages", []):
                actual = site_identity(page)
                if actual and canonical_host(page["url"]) == canonical_host(website) and names_match(actual, company_name):
                    return website
    except (usage.BudgetExceeded, httpx.HTTPError):
        raise
    except Exception:
        logger.warning("Company website lookup failed")
    return None


async def _scrape_and_extract(
    standalone_items: list[dict],
    context: dict,
    request_id: str,
    user_id: str,
) -> list[dict]:
    semaphore = asyncio.Semaphore(25)

    async def process_item(item: dict) -> dict:
        url = canonical_website(item["url"])
        failure = None
        async with semaphore:
            try:
                async with asyncio.timeout(usage.remaining_seconds()):
                    _, structured = await scrape_url_with_discovery(
                        url, homepage_first=True, evidence=True, preferred_url=item["url"],
                    )
            except TimeoutError:
                structured, failure = {}, "budget_exhausted"
        return {
            "url": url,
            "title": item.get("title") or canonical_host(url),
            "evidence_pages": structured.get("evidence_pages") or [],
            "failure": failure,
        }

    pages = await asyncio.gather(*(process_item(item) for item in standalone_items))
    return await extract_leads_from_pages(pages, context)


async def _verify_lead_emails(enriched: list[dict]) -> None:
    """
    Verify the ``contact_email`` on each enriched lead in place, attaching:
      • email_verified   (bool)
      • email_confidence (high|medium|low)
      • email_verify_method / email_verify_reason
    Leads without a syntactically valid email are left untouched.
    """
    _email_re = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
    to_verify = [
        e for e in enriched
        if (str(e.get("contact_email") or "").strip()
            and str(e.get("contact_email")).strip().lower() != "null"
            and _email_re.match(str(e.get("contact_email")).strip()))
    ]
    if not to_verify:
        return

    emails = [str(e.get("contact_email")).strip() for e in to_verify]
    logger.info("Verifying deliverability of %d lead email(s)...", len(emails))
    try:
        # The user's paid provider (if any) is used; the slow SMTP probe stays off in bulk runs.
        user_cfg = current_verifier.get()
        cfg = VerifierConfig(smtp_probe=False, provider=user_cfg.provider if user_cfg else None)
        results = await verify_emails_batch(emails, concurrency=8, config=cfg)
    except Exception as exc:
        logger.warning("Email verification batch failed: %s", exc)
        for lead in to_verify:
            lead["_stage_failed"] = True
        return

    for lead, res in zip(to_verify, results, strict=False):
        lead["email_verified"] = res.get("verified")
        lead["email_confidence"] = res.get("confidence")
        lead["email_verify_method"] = res.get("method")
        lead["email_verify_reason"] = res.get("reason")
        lead["email_status"] = res.get("status")
        lead["email_checked_at"] = res.get("checked_at")
        lead["email_catch_all"] = res.get("catch_all")


async def _enrich_leads_with_decision_makers(
    enriched: list[dict],
    request_payload: dict,
    request_id: str
) -> list[dict]:
    """
    Find key decision-makers at each company via Google Dorking + Serper,
    using titles derived from the Ideal Customer Profile (ICP).
    """
    if not enriched:
        return []

    # 1. Derive search roles from the campaign's ideal lead profile
    ideal_lead_profile = request_payload.get("ideal_lead_profile") or request_payload.get("icp") or ""
    structured_roles = (request_payload.get("icp_dimensions") or {}).get("target_roles") or []
    target_roles = (request_payload.get("_target_roles")
                    or [role.strip() for role in structured_roles if role.strip()]
                    or extract_explicit_decision_maker_roles_from_icp(ideal_lead_profile))
    if not target_roles and not request_payload.get("_skip_people_model"):
        try:
            target_roles = await extract_target_outreach_roles(ideal_lead_profile)
        except LLMCompletionError as exc:
            request_payload["_skip_people_model"] = discovery_failure_code(exc)
    if not target_roles and re.search(r"\b(?:MLOps|data engineering|enterprise AI|generative AI)\b", ideal_lead_profile, re.I):
        target_roles = ["CIO", "CTO", "Chief Data Officer", "Head of AI", "Head of Data Engineering"]
    logger.info("Outreach target roles: %s", target_roles)

    if not target_roles:
        target_roles = ["CEO", "Founder", "Owner"]
    request_payload["_target_roles"] = target_roles

    # Format the roles query part: e.g. ("CEO" OR "Founder" OR "CTO")
    roles_query_part = " OR ".join(f'"{r}"' for r in target_roles)
    roles_query_part = f"({roles_query_part})"

    # Limit concurrency for decision-maker Serper calls
    semaphore = asyncio.Semaphore(3)
    dimensions = request_payload.get("icp_dimensions") or {}

    async def _dm_search(query: str, company_name: str) -> list[dict]:
        async with semaphore:
            with search_location(dimensions.get("search_country"), dimensions.get("search_language")):
                data = await fetch_leads_from_serper(query)
            candidates = await extract_decision_makers_from_serper(
                data.get("organic", []), company_name, target_roles, use_model=not request_payload.get("_skip_people_model"),
            )
        return [
            dm for dm in candidates
            if is_named_contact(dm) and is_decision_maker_title(dm.get("title"), target_roles)
        ]

    async def find_dms_for_lead(lead: dict) -> dict:
        raw_company = lead.get("company_name") or lead.get("title") or ""
        company_name = clean_company_name(raw_company)
        if not company_name:
            lead["decision_makers"] = []
            return lead

        dms: list[dict] = []

        try:
            # Tier 1 — targeted, role-based Google Dork search.
            query = f'site:linkedin.com/in/ "{company_name}" {roles_query_part}'
            logger.info("Searching decision-makers for '%s' (cleaned: '%s') using query: %s", raw_company, company_name, query)
            try:
                dms = await _dm_search(query, company_name)
            except LLMCompletionError as exc:
                lead["_people_error"] = discovery_failure_code(exc)
            logger.info("Found %d role-matched decision makers for '%s'", len(dms), company_name)

            # Use the second search on a different source without adding a third paid search.
            if not dms:
                website = lead.get("website") or lead.get("source_url") or ""
                host = canonical_host(website)
                if host:
                    query = f'site:{host} (leadership OR management OR team) {roles_query_part}'
                    async with semaphore:
                        with search_location(dimensions.get("search_country"), dimensions.get("search_language")):
                            data = await fetch_leads_from_serper(query)
                    dms = official_profile_buyers(data.get("organic", []), website, company_name, target_roles)
                elif not lead.get("_people_error"):
                    dms = await _dm_search(f'site:linkedin.com/in/ "{company_name}"', company_name)
            if not dms and (lead.get("_people_error") or request_payload.get("_skip_people_model")):
                lead["_stage_failed"] = True

        except usage.BudgetExceeded:
            raise
        except Exception as exc:
            lead["_people_error"] = (search_failure_code(exc.response) if isinstance(exc, httpx.HTTPStatusError)
                                     else discovery_failure_code(exc))
            logger.warning("Buyer lookup failed request_id=%s category=%s", request_id, lead["_people_error"])
            lead["_stage_failed"] = True
            dms = []

        lead["decision_makers"] = dms
        return lead

    # Enrich all leads concurrently with a per-lead timeout so a single hung
    # Serper/LLM call cannot stall the entire pipeline indefinitely.
    _DM_TIMEOUT = 120  # seconds per company

    async def _safe_find_dms(lead: dict) -> dict:
        try:
            return await asyncio.wait_for(find_dms_for_lead(lead), timeout=_DM_TIMEOUT)
        except asyncio.TimeoutError:
            company = lead.get("company_name") or lead.get("title") or "unknown"
            logger.warning("DM enrichment timed out for '%s'", company)
            lead["_stage_failed"] = True
            lead["_people_error"] = "provider_unavailable"
            lead["decision_makers"] = []
            return lead
        except usage.BudgetExceeded:
            lead["_stage_failed"] = True
            return lead
        except Exception as exc:
            company = lead.get("company_name") or lead.get("title") or "unknown"
            logger.warning("DM enrichment failed for '%s': %s", company, exc)
            lead["_stage_failed"] = True
            lead["decision_makers"] = []
            return lead

    enriched = await asyncio.gather(*(_safe_find_dms(lead) for lead in enriched))
    return enriched


async def _enrich_buyer_posts(batch: list[dict]) -> None:
    """Run optional activity research only after the buyers have been saved."""
    semaphore = asyncio.Semaphore(10)

    async def enrich(lead: dict, dm: dict) -> None:
        person_name = str(dm.get("name") or "").strip()
        company_name = clean_company_name(lead.get("company_name") or lead.get("title") or "")
        if not person_name or not company_name:
            return
        query = (
            f'site:linkedin.com/posts OR site:linkedin.com/feed/update '
            f'"{person_name}" "{company_name}"'
        )
        try:
            async with semaphore, asyncio.timeout(120):
                data = await fetch_leads_from_serper(query)
                summary = await summarize_linkedin_posts_from_serper(
                    data.get("organic", []), person_name=person_name, company_name=company_name,
                )
                dm["recent_activity_summary"] = summary.get("recent_activity_summary")
                dm["recent_posts"] = summary.get("recent_posts") or []
        except usage.BudgetExceeded:
            lead["_stage_failed"] = True
        except Exception:
            lead["_stage_failed"] = True
            logger.warning("Optional public post summary failed")

    await asyncio.gather(*(enrich(lead, dm) for lead in batch for dm in lead.get("decision_makers") or []
                           if dm.get("linkedin_url")))


# ── Top-level pipeline ────────────────────────────────────────────────────────

async def _complete_discovery_run(
    request_id: str,
    *,
    started: float,
    requested: int,
    accepted: int,
    needs_review: int,
    excluded: int,
    reasons: list[str],
    failure_reason: str | None = None,
    research_mode: str | None = None,
    enrichment: dict | None = None,
) -> None:
    if accepted and accepted >= requested:
        outcome = "complete"
    elif accepted:
        outcome = "partial"
    elif any(reason in _RUN_FAILURE_MESSAGES for reason in reasons):
        outcome = "failed"
    else:
        outcome = "empty"
    if outcome in {"partial", "empty"} and not reasons:
        reasons = ["no_qualified_companies"]
    summary = {
        "outcome": outcome,
        "requested": requested,
        "accepted": accepted,
        "needs_review": needs_review,
        "excluded": excluded,
        "reason_codes": list(dict.fromkeys(reasons)),
    }
    if research_mode is not None:
        summary.update(research_mode=research_mode, enrichment=enrichment)
    if outcome == "failed" and failure_reason is None:
        failure_reason = _RUN_FAILURE_MESSAGES[next(reason for reason in reasons if reason in _RUN_FAILURE_MESSAGES)]
    await update_request_status(
        request_id, "Failed" if outcome == "failed" else "Completed",
        time_taken=round(time.monotonic() - started, 2), result_summary=summary,
        failure_reason=failure_reason,
    )


async def _enrich_qualified(
    request_id: str, payload: dict, companies: list[dict], reasons: list[str], *, direct: bool = False,
) -> dict:
    """Checkpoint completed work in small batches. Missing contacts and failed lookups are distinct outcomes."""
    from app.services.company_enrichment import enrich_leads_with_market_signals

    mode = payload.get("research_mode", "deep")
    if "provider_rate_limited" in reasons:
        payload["_skip_people_model"] = "provider_rate_limited"
    phases = {}
    if mode != "quick":
        phases["people"] = lambda batch: _enrich_leads_with_decision_makers(batch, payload, request_id)
        if not direct:
            phases["email"] = _verify_lead_emails
    if mode == "deep":
        phases["posts"] = _enrich_buyer_posts
        if direct:
            phases["company_profiles"] = _attach_linkedin_to_supplied_companies
        else:
            phases["technology"] = _attach_tech_stacks_to_leads
            if settings.ENABLE_SIGNAL_ENRICHMENT:
                phases["signals"] = enrich_leads_with_market_signals

    for stage, run in phases.items():
        if stage in {"posts", "company_profiles", "technology", "signals"} and (
            "provider_rate_limited" in reasons or "provider_credentials" in reasons
        ):
            continue
        candidates = [lead for lead in companies if stage not in lead.get("_completed_stages", [])]
        if stage == "posts":
            candidates = [lead for lead in candidates if "people" in lead.get("_completed_stages", [])]
        if stage == "signals":
            already_scanned = len(companies) - len(candidates)
            candidates = candidates[:max(0, settings.SIGNAL_ENRICH_MAX_LEADS - already_scanned)]
        width = 3 if stage == "people" else 10
        for start in range(0, len(candidates), width):
            if "budget_exhausted" in reasons or usage.budget_exhausted() or not await request_exists(request_id):
                break
            batch = candidates[start:start + width]
            try:
                with usage.stage(stage):
                    await run(batch)
            except usage.BudgetExceeded:
                reasons.append("budget_exhausted")
                break
            except Exception as exc:
                if stage == "people":
                    reasons.append(discovery_failure_code(exc))
                    break
                logger.warning("Optional enrichment failed request_id=%s stage=%s", request_id, stage)
                continue
            if not await request_exists(request_id):
                break
            errors = [code for lead in batch if (code := lead.pop("_people_error", None))]
            if stage == "people" and payload.get("_skip_people_model"):
                reasons.append(payload["_skip_people_model"])
            reasons.extend(errors)
            for lead in batch:
                lead.setdefault("_completed_stages", [])
                if not lead.pop("_stage_failed", False):
                    lead["_completed_stages"].append(stage)
            writes = batch
            if stage == "posts":
                writes = [{**lead, "_update_posts_only": True} for lead in batch]
            elif stage != "people":
                writes = [{**lead, "decision_makers": []} for lead in batch]
            await save_enriched_leads_to_db(request_id, payload["user_id"], writes)
            if "provider_rate_limited" in errors or "provider_credentials" in errors:
                break

    missing = [set(phases) - set(lead.get("_completed_stages", [])) for lead in companies]
    pending = [stage for stage in phases if any(stage in stages for stages in missing)]
    return {
        "status": "not_requested" if not phases else "partial" if pending else "complete",
        "completed": sum(not stages for stages in missing) if phases else 0,
        "total": len(companies),
        "pending_stages": pending,
    }


async def run_lead_pipeline(request_id: str, request_payload: dict) -> list[dict]:
    """Discover and qualify unique companies before spending on deeper enrichment."""
    started = time.monotonic()
    target = max(1, int(request_payload.get("num_leads") or 10))
    user_id = str(request_payload.get("user_id", ""))
    previous = await load_pipeline_companies(request_id, user_id)
    saved_accepted = [lead for lead in previous if lead["qualification_status"] == "accepted"]
    accepted: dict[str, dict] = {}
    excluded: set[str] = set()
    candidate_hosts = {canonical_host(lead["website"]) for lead in previous}
    classified_urls: set[str] = set()
    reasons: list[str] = []
    failure_reason = None
    cap = max(0, settings.MAX_LEADS_TO_PROCESS)

    async def classify(items: list[dict]) -> tuple[list[dict], list[dict]]:
        unique = _deduplicate_urls(items)
        eligible_urls = {item["url"] for item in unique}
        for item in items:
            url = item.get("url") or item.get("link")
            host = canonical_host(url)
            if host and url not in eligible_urls:
                excluded.add(host)
        pending = [
            item for item in unique
            if item["url"] not in classified_urls and canonical_host(item["url"]) not in candidate_hosts
        ]
        remaining = cap - len(classified_urls)
        if len(pending) > remaining:
            reasons.append("budget_exhausted")
            pending = pending[:remaining]
        classified_urls.update(item["url"] for item in pending)
        if not pending:
            return [], []
        standalone, directories, errors = await process_serper_results_batch(pending)
        reasons.extend(errors)
        return standalone, directories

    try:
        request_payload = await normalize_lead_request_payload(request_payload)
        dimensions = request_payload.get("icp_dimensions") or {}
        icp_text = request_payload.get("ideal_lead_profile") or request_payload.get("icp") or ""
        seller_names = {
            name for name in (extract_seller_name(icp_text), (request_payload.get("title") or "").lower().strip()) if name
        }

        attempted: set[str] = set()
        pending_queries: list[str] = []
        rounds = 0
        while len(saved_accepted) + len(accepted) < target:
            if usage.budget_exhausted() or len(classified_urls) >= cap:
                reasons.append("budget_exhausted")
                break
            if not pending_queries:
                if rounds >= 2:
                    break
                query_payload = ({**request_payload, "_extra_queries_round": 1, "_previous_queries": sorted(attempted)}
                                 if rounds else request_payload)
                generated = await _generate_and_store_queries(request_id, query_payload)
                rounds += 1
                if not generated:
                    reasons.append("invalid_model_output")
                    failure_reason = "Could not generate search queries. Check the selected AI model and your ideal customer profile."
                    break
                for query in generated:
                    key = " ".join(query.casefold().split())
                    if key and key not in attempted:
                        pending_queries.append(query)
                        attempted.add(key)
                if not pending_queries:
                    break
            # Spend on another group only if the prior group fell short.
            queries, pending_queries = pending_queries[:3], pending_queries[3:]
            with usage.stage("company_search"), search_location(dimensions.get("search_country"), dimensions.get("search_language")):
                raw, errors = await _fetch_all_serper_results(queries)
            reasons.extend(errors)
            if not raw:
                if pending_queries and not errors:
                    continue
                break
            standalone, directories = await classify(raw)

            while (standalone or directories) and len(saved_accepted) + len(accepted) < target:
                if not standalone:
                    batch, directories = directories[:2], directories[2:]
                    nested, more_directories = await classify(await _expand_directories(batch))
                    standalone.extend(nested)
                    excluded.update(host for item in more_directories if (host := canonical_host(item["url"])))
                    continue

                size = min(3, target - len(saved_accepted) - len(accepted))
                batch, standalone = standalone[:size], standalone[size:]
                unique = []
                for item in batch:
                    host = canonical_host(item["url"])
                    if host and host not in candidate_hosts:
                        candidate_hosts.add(host)
                        unique.append(item)
                if not unique:
                    continue
                extracted = await _scrape_and_extract(unique, request_payload, request_id, user_id)
                qualified_batch = []
                for lead in extracted:
                    url = lead.get("website") or lead.get("source_url") or lead.get("page_url")
                    host = canonical_host(url)
                    if not host or host in accepted:
                        continue
                    lead["website"] = lead["source_url"] = canonical_website(url)
                    stage_error = lead.get("enrichment_failure_code")
                    if stage_error:
                        reasons.append(stage_error)
                    if _is_seller_or_junk_lead(lead, seller_names):
                        disposition, reason = "excluded", "seller_or_junk"
                    elif lead.get("enrichment_failed"):
                        disposition, reason = "needs_review", stage_error or "provider_unavailable"
                    elif lead.get("qualification_reason") == "not_a_buyer":
                        disposition, reason = "excluded", "not_a_buyer"
                    elif lead.get("qualification_reason") == "identity_unconfirmed":
                        disposition, reason = "needs_review", "identity_unconfirmed"
                    elif criterion := required_criterion_reason(lead, dimensions):
                        disposition, reason = criterion
                    elif lead.get("qualification_reason") == "buyer_fit_unconfirmed":
                        disposition, reason = "needs_review", "buyer_fit_unconfirmed"
                    elif not is_qualified_company(lead) or (
                        settings.ICP_FILTER_ENABLED and not filter_leads_by_icp([lead], dimensions)
                    ):
                        disposition, reason = "excluded", "low_icp_fit"
                    else:
                        disposition, reason = "accepted", None
                    lead.update(qualification_status=disposition, qualification_reason=reason)
                    if disposition == "accepted":
                        accepted[host] = lead
                    if disposition == "excluded":
                        excluded.add(host)
                    else:
                        qualified_batch.append(lead)
                if not await request_exists(request_id):
                    return []
                await save_enriched_leads_to_db(request_id, user_id, qualified_batch)
                if any(code in reasons for code in ("provider_rate_limited", "provider_credentials", "budget_exhausted")):
                    break
            if len(saved_accepted) + len(accepted) >= target or reasons:
                break
    except (LLMCompletionError, ConnectionRequired, usage.BudgetExceeded) as exc:
        reasons.append(discovery_failure_code(exc))

    enriched = [*saved_accepted, *accepted.values()]
    if not await request_exists(request_id):
        return []
    enrichment = await _enrich_qualified(request_id, request_payload, enriched, reasons)
    if not await request_exists(request_id):
        return []

    if usage.budget_exhausted():
        reasons.append("budget_exhausted")
    saved = await get_pipeline_dispositions(request_id, user_id)
    await _complete_discovery_run(
        request_id, started=started, requested=target, accepted=list(saved.values()).count("accepted"),
        needs_review=list(saved.values()).count("needs_review"), excluded=len(excluded - saved.keys()),
        reasons=reasons, failure_reason=failure_reason,
        research_mode=request_payload.get("research_mode"), enrichment=enrichment,
    )
    return enriched


async def _resolve_company(raw_company: str) -> dict | None:
    """Confirm the company on its own site before looking for employees."""
    from app.core.company_evidence import site_identity

    raw = (raw_company or "").strip()
    if not raw:
        return None

    async with _RESOLVE_SEM:
        try:
            looks_like_domain = bool(re.fullmatch(r"(?:(?:https?:)?//)?[\w-]+(?:\.[\w-]+)+(?::\d+)?(?:[/?#]\S*)?", raw, re.I))

            website: str | None = None
            company_name = raw
            provided = {"evidence_status": "provided", "method": "user_input"}
            provenance = {"company_name": provided}
            confirmed = False

            if looks_like_domain:
                website = canonical_website(raw)
                if not website:
                    return None
                company_name = canonical_host(website)
                provenance = {"website": provided, "company_name": {"evidence_status": "unconfirmed"}}
                async with asyncio.timeout(usage.remaining_seconds()):
                    _, data = await scrape_url_with_discovery(website, evidence=True, homepage_only=True)
                for page in data.get("evidence_pages", []):
                    identity = site_identity(page)
                    if identity and canonical_host(page["url"]) == canonical_host(website):
                        company_name, confirmed = identity, True
                        provenance["company_name"] = {
                            "source_url": page["url"], "evidence_status": "observed", "evidence_text": identity,
                            "method": "organization_metadata" if page["structured"].get("company_name") else "page_title",
                        }
                        break
            else:
                website = await asyncio.wait_for(
                    _fetch_company_website_fallback(company_name), timeout=30
                )
                confirmed = bool(website)
                if website:
                    provenance["website"] = {"source_url": website, "evidence_status": "observed", "method": "site_identity"}

            if not website or str(website).lower() == "null":
                logger.warning("Could not resolve a website for company '%s'", raw)
                return None

            return {
                "company_name": company_name,
                "title": company_name,
                "website": website,
                "source_url": website,
                "match_score": None,
                "company_origin": "provided",
                "qualification_status": "accepted" if confirmed else "needs_review",
                "qualification_reason": None if confirmed else "identity_unconfirmed",
                "provenance": provenance,
            }
        except (usage.BudgetExceeded, httpx.HTTPError):
            raise
        except asyncio.TimeoutError:
            logger.warning("Timed out resolving company '%s' — skipping", raw)
            return None
        except Exception as exc:
            logger.warning("Error resolving company '%s': %s", raw, exc)
            return None


async def run_direct_companies_pipeline(
    request_id: str,
    companies: list[str],
    target_roles: list[str],
    user_id: str,
    research_mode: str = "standard",
) -> list[dict]:
    """
    Pipeline for the 'direct companies → decision makers' flow.

    Skips query generation / Serper discovery / URL classification. For each
    user-supplied company it resolves the official website + LinkedIn, finds
    decision makers (using the user-provided target roles), then persists the
    enriched leads with the same storage path as the ICP flow.
    """
    started = time.monotonic()
    unique_companies = list({value.strip().casefold(): value.strip() for value in companies if value.strip()}.values())
    reasons = []
    saved = await load_pipeline_companies(request_id, user_id)
    by_domain = {canonical_host(row["website"]): row for row in saved}
    completed = {row.get("_input_index") for row in saved}
    pending = [(idx, value) for idx, value in enumerate(unique_companies) if idx not in completed]
    for start in range(0, len(pending), 10):
        if usage.budget_exhausted():
            break
        batch = pending[start:start + 10]
        with usage.stage("company_resolution"):
            resolved = await asyncio.gather(*(_resolve_company(value) for _, value in batch), return_exceptions=True)
        fresh = []
        for (idx, _), result in zip(batch, resolved, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, httpx.HTTPStatusError):
                reasons.append(search_failure_code(result.response))
            elif isinstance(result, Exception):
                reasons.append(discovery_failure_code(result))
            elif result and (host := canonical_host(result.get("website"))) and host not in by_domain:
                result["_input_index"] = idx
                by_domain[host] = result
                fresh.append(result)
        if not await request_exists(request_id):
            return []
        await save_enriched_leads_to_db(request_id, user_id, fresh)
    enriched = [item for item in by_domain.values() if item.get("qualification_status") == "accepted"]

    roles = [role.strip() for role in (target_roles or []) if role and role.strip()]
    request_payload = {
        "ideal_lead_profile": f"Decision Makers: {', '.join(roles)}" if roles else "",
        "_target_roles": roles,
        "user_id": user_id,
        "research_mode": research_mode,
    }
    enrichment = await _enrich_qualified(request_id, request_payload, enriched, reasons, direct=True)

    if usage.budget_exhausted():
        reasons.append("budget_exhausted")
    if not await request_exists(request_id):
        return []
    await _complete_discovery_run(
        request_id, started=started, requested=len(unique_companies), accepted=len(enriched),
        needs_review=len(by_domain) - len(enriched), excluded=0, reasons=reasons,
        research_mode=research_mode, enrichment=enrichment,
    )
    return enriched


@bind_owner
async def run_direct_companies_background(
    request_id: str,
    companies: list[str],
    target_roles: list[str],
    user_id: str,
    serper_api_key: str | None = None,
    research_mode: str = "standard",
) -> None:
    try:
        require_connection()
        async with usage.tracked(user_id, request_id):
            await run_direct_companies_pipeline(request_id, companies, target_roles, user_id, research_mode)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error("Direct pipeline stopped request_id=%s exception_type=%s", request_id, type(exc).__name__)
        try:
            await fail_pending_request(
                request_id, str(exc) if isinstance(exc, ConnectionRequired) else "The run stopped unexpectedly (%s). Please try again." % type(exc).__name__,
                reason_code=discovery_failure_code(exc),
            )
        except Exception:
            pass


# ── ICP filtering ─────────────────────────────────────────────────────────────

ICP_SCORE_THRESHOLD = settings.ICP_SCORE_THRESHOLD


def filter_leads_by_icp(
    leads: list[dict], icp_dimensions: dict | None, threshold: int | None = None
) -> list[dict]:
    """Drop leads scoring below the threshold or whose employee size cannot fit the ICP range.

    Leads whose enrichment failed are always kept: they have no score because the AI step failed, not because
    they are a poor fit. Only applied by the pipeline when settings.ICP_FILTER_ENABLED is true.
    """
    if not leads:
        return leads
    min_score = ICP_SCORE_THRESHOLD if threshold is None else threshold

    def _score(lead: dict) -> int:
        try:
            return int(float(str(lead.get("match_score") or "0").split("/")[0].strip()))
        except (ValueError, TypeError):
            return 0

    leads = [ld for ld in leads if ld.get("enrichment_failed") or _score(ld) >= min_score]

    icp_employee_range: tuple[int, int] | None = None
    if isinstance(icp_dimensions, dict):
        firmographic = icp_dimensions.get("firmographic") or {}
        ftext = firmographic.get("value", "") if isinstance(firmographic, dict) else str(firmographic)
        icp_employee_range = parse_employee_range(ftext)

    if icp_employee_range is None:
        return leads

    filtered = []
    for lead in leads:
        emp_str = lead.get("employee_size_estimate") or ""
        if not emp_str:
            filtered.append(lead)
            continue
        lead_range = parse_employee_range(str(emp_str))
        if lead_range is None or ranges_overlap(icp_employee_range, lead_range):
            filtered.append(lead)
        else:
            logger.info(
                "ICP filter: excluded lead '%s' employee_size='%s' outside ICP range %s",
                lead.get("company_name", ""), emp_str, icp_employee_range,
            )
    return filtered


# ── Background pipeline task ──────────────────────────────────────────────────

async def _load_verifier(user_id: str) -> None:
    """Make the user's email-verification settings (provider, key) available to this run."""
    try:
        from app.db.users import get_user_by_id

        current_verifier.set(VerifierConfig.from_user(await get_user_by_id(user_id)))
    except Exception as exc:  # verification settings are optional; never block a run on them
        logger.warning("Could not load email verifier settings for user %s: %s", user_id, exc)


@bind_owner
async def run_pipeline_background(
    request_id: str, data_dict: dict, user_id: str, serper_api_key: str | None = None
) -> None:
    try:
        require_connection()
        data_dict["user_id"] = user_id
        await _load_verifier(user_id)
        async with usage.tracked(user_id, request_id):
            await run_lead_pipeline(request_id, data_dict)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error("Discovery pipeline stopped request_id=%s exception_type=%s", request_id, type(exc).__name__)
        try:
            await fail_pending_request(
                request_id, str(exc) if isinstance(exc, ConnectionRequired) else "The run stopped unexpectedly (%s). Please try again." % type(exc).__name__,
                reason_code=discovery_failure_code(exc),
            )
        except Exception:
            pass


# ── Retry a failed lead enrichment ────────────────────────────────────────────

async def retry_lead_enrichment(lead_id: str, user_id: str) -> dict:
    """Re-run the AI extraction for one lead whose enrichment failed. Raises LookupError if the lead is gone.

    Returns {"lead_id", "enrichment_failed", "reason"}; a still-failing lead keeps its failure marker.
    """
    from app.db.icp_profiles import get_icp_profile
    from app.db.leads import get_lead_for_user

    lead = await get_lead_for_user(lead_id, user_id)
    if not lead:
        raise LookupError("Lead not found")
    request_id = lead.get("request_id") or ""
    req = await get_request_by_id(request_id, user_id) or {}
    profile = await get_icp_profile(request_id) if req else None
    dimensions = {
        key: value for key, value in (profile or {}).items()
        if key not in ("_id", "request_id", "generated_at", "created_at", "updated_at", "queries")
    }
    context = {
        "business_type": req.get("business_type") or "",
        "target_location": req.get("target_location") or "",
        "ideal_lead_profile": req.get("ideal_lead_profile") or "",
        "title": req.get("title") or "",
        "icp_dimensions": dimensions or req.get("icp_dimensions") or {},
        "research_mode": req.get("research_mode", "deep"),
    }
    item = {"url": lead.get("url") or "", "title": lead.get("title") or "", "snippet": lead.get("snippet") or ""}
    results = await _scrape_and_extract([item], context, request_id, user_id)
    if not results:
        raise RuntimeError("Nothing could be extracted for this lead")
    result = results[0]
    if req.get("request_type") != "direct_companies":
        criterion = required_criterion_reason(result, context["icp_dimensions"])
        reason = result.get("qualification_reason")
        if result.get("enrichment_failed") or criterion or reason or not is_qualified_company(result):
            result["qualification_status"] = "needs_review"
            result["qualification_reason"] = reason or (criterion[1] if criterion else "low_icp_fit")
        else:
            result["qualification_status"] = "accepted"
    result["source_url"] = lead.get("url") or result.get("source_url")
    await save_enriched_leads_to_db(request_id, user_id, [result])
    return {
        "lead_id": lead_id,
        "enrichment_failed": bool(result.get("enrichment_failed")),
        "reason": result.get("enrichment_failure_reason"),
    }


# ── Leads retrieval ───────────────────────────────────────────────────────────

async def _get_request_companies(request_id: str, request: dict) -> list[dict]:
    direct = request.get("request_type") == "direct_companies"
    leads = await get_normalized_leads_for_request(request_id, qualified_only=not direct, include_review=True)
    roles = request.get("target_roles") or extract_explicit_decision_maker_roles_from_icp(request.get("ideal_lead_profile") or "")
    for lead in leads:
        if direct:
            lead["company_origin"] = lead.get("company_origin") or "provided"
            lead["match_score"] = None
        if roles:
            lead["decision_makers"] = [
                contact for contact in lead["decision_makers"] if is_decision_maker_title(contact.get("title"), roles)
            ]
        if not is_named_contact({"name": lead.get("contact_name")}) or (
            roles and not is_decision_maker_title(lead.get("contact_title"), roles)
        ):
            lead["contact_name"] = lead["contact_title"] = None
    return leads


async def get_leads_for_request(request_id: str, user_id) -> dict:
    from fastapi import HTTPException
    from app.services.competitor_service import get_competitors
    doc = await get_request_by_id(request_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Lead request not found")

    leads = await _get_request_companies(request_id, doc)
    competitors: list[dict] = []
    if doc.get("research_mode", "deep") == "deep" and doc.get("request_type") != "direct_companies":
        try:
            comp_doc = await get_competitors(request_id, str(user_id))
            competitors = comp_doc.get("competitors", []) or []
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        except Exception as exc:
            logger.warning("Failed to load competitors for request %s: %s", request_id, exc)
    return {
        "request_id": str(doc.get("_id")),
        "status": doc.get("status"),
        "failure_reason": doc.get("failure_reason"),
        "time_taken": doc.get("time_taken"),
        "usage": await usage.request_usage(str(user_id), request_id) if doc.get("research_mode") else None,
        **({"result_summary": doc["result_summary"]} if doc.get("result_summary") is not None else {}),
        "queries": doc.get("queries", []),
        "leads": leads,
        "competitors": competitors,
        "total_found": len(leads),
        "user_query": {
            "title": doc.get("title"),
            "business_type": doc.get("business_type"),
            "ideal_lead_profile": doc.get("ideal_lead_profile"),
            "budget_target_size": doc.get("budget_target_size"),
            "target_location": doc.get("target_location"),
            "created_at": doc.get("created_at").isoformat() if doc.get("created_at") else None,
            "status": doc.get("status"),
        },
    }


async def get_decision_makers_service(request_id: str, user_id) -> dict:
    from fastapi import HTTPException
    doc = await get_request_by_id(request_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Lead request not found")

    leads = await _get_request_companies(request_id, doc)
    dms = [
        {**contact, "lead_id": lead["id"], "company_name": lead["company_name"]}
        for lead in leads for contact in lead["decision_makers"]
    ]
    return {
        "request_id": request_id,
        "total_contacts": len(dms),
        "decision_makers": dms,
    }


async def get_request_status_summary(request_id: str, user_id) -> dict:
    from fastapi import HTTPException
    doc = await get_request_by_id(request_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Lead request not found")

    discovery_ids = {request_id} if doc.get("request_type") != "direct_companies" else set()
    counts = await count_enriched_leads_by_request([request_id], discovery_request_ids=discovery_ids)
    return {
        "request_id": request_id,
        "status": doc.get("status", "Pending"),
        "leads_count": counts.get(request_id, {}).get("count", 0),
        "queries_count": len(doc.get("queries", [])),
        **({"failure_reason": doc["failure_reason"]} if doc.get("failure_reason") else {}),
        **({"result_summary": doc["result_summary"]} if doc.get("result_summary") is not None else {}),
    }
