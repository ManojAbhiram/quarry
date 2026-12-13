"""Lead pipeline end to end with every external call (LLM, Serper, scraping) mocked."""
from datetime import datetime

import pytest

from app import jobs
from app.db.models import TABLES
from app.services import leads as svc
from app.services import pipeline_jobs


@pytest.fixture
async def request_row(db):
    rid = await TABLES["requests"].insert({
        "title": "Rockets", "status": "Pending", "user_id": "u1", "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(), "business_type": "aerospace", "ideal_lead_profile": "rocket makers",
    })
    return rid


def _mock_pipeline(monkeypatch, extracted, *, queries=("q1", "q2"), serper=None):
    async def normalize(p):
        return p

    async def gen(request_id, payload):
        return list(queries)

    async def fetch(qs):
        return (serper if serper is not None else [{"url": "https://acme.test", "title": "Acme"}]), []

    async def classify(results):
        return list(results), [], []

    async def scrape(batch, ctx, rid, uid):
        return [dict(x) for x in extracted]

    async def passthrough(leads, *a, **k):
        return leads

    monkeypatch.setattr(svc, "normalize_lead_request_payload", normalize)
    monkeypatch.setattr(svc, "_generate_and_store_queries", gen)
    monkeypatch.setattr(svc, "_fetch_all_serper_results", fetch)
    monkeypatch.setattr(svc, "process_serper_results_batch", classify)
    monkeypatch.setattr(svc, "_scrape_and_extract", scrape)
    monkeypatch.setattr(svc, "_enrich_leads_with_decision_makers", passthrough)
    monkeypatch.setattr(svc, "_attach_tech_stacks_to_leads", passthrough)
    import app.services.company_enrichment as ce

    monkeypatch.setattr(ce, "enrich_leads_with_linkedin_firmographics", passthrough)
    monkeypatch.setattr(ce, "enrich_leads_with_market_signals", passthrough)


async def _status(rid):
    return await TABLES["requests"].get(_id=rid)


async def test_pipeline_completes_and_saves_leads(request_row, monkeypatch):
    good = {"company_name": "Acme", "website": "https://acme.test", "source_url": "https://acme.test/about",
            "match_score": "82", "buying_signals": "hiring"}
    _mock_pipeline(monkeypatch, [good])
    out = await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 1, "title": "Rockets"})
    assert len(out) == 1
    req = await _status(request_row)
    assert req["status"] == "Completed"
    rows = await TABLES["leads"].find()
    assert len(rows) == 1 and rows[0]["match_score"] == 82.0
    assert rows[0]["enrichment_failed"] is False


async def test_one_lead_run_only_processes_one_candidate_after_a_match(request_row, monkeypatch):
    results = [{"url": f"https://installer-{i}.test", "title": f"Installer {i}"} for i in range(10)]
    _mock_pipeline(monkeypatch, [], serper=results)
    scraped = []

    async def scrape(batch, payload, request_id, user_id):
        scraped.extend(item["url"] for item in batch)
        return [{"company_name": item["title"], "website": item["url"], "match_score": "82"} for item in batch]

    monkeypatch.setattr(svc, "_scrape_and_extract", scrape)
    leads = await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 1})

    assert len(scraped) == 1
    assert len(leads) == 1
    assert (await _status(request_row))["status"] == "Completed"


async def test_failed_enrichment_is_persisted_and_exposed(request_row, monkeypatch):
    failed = {"company_name": "Acme", "website": "https://acme.test", "source_url": "https://acme.test",
              "enrichment_failed": True, "enrichment_failure_reason": "The AI provider was unreachable or rejected the request."}
    _mock_pipeline(monkeypatch, [failed])
    await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 1})
    from app.db.leads import get_normalized_leads_for_request

    leads = await get_normalized_leads_for_request(request_row)
    assert leads[0]["enrichment_failed"] is True
    assert "AI provider" in leads[0]["enrichment_failure_reason"]


async def test_no_queries_fails_the_request_with_reason(request_row, monkeypatch):
    _mock_pipeline(monkeypatch, [], queries=())
    assert await svc.run_lead_pipeline(request_row, {"user_id": "u1"}) == []
    req = await _status(request_row)
    assert req["status"] == "Failed" and "search queries" in req["failure_reason"]


async def test_successful_empty_search_completes_with_no_matches(request_row, monkeypatch):
    _mock_pipeline(monkeypatch, [], serper=[])
    assert await svc.run_lead_pipeline(request_row, {"user_id": "u1"}) == []
    req = await _status(request_row)
    assert req["status"] == "Completed"
    assert req["result_summary"]["outcome"] == "empty"
    assert req["result_summary"]["reason_codes"] == ["no_qualified_companies"]


async def test_classifier_rate_limit_is_a_failed_run(request_row, monkeypatch):
    from app.services import llm
    from app.services.ai_providers import ProviderError

    _mock_pipeline(monkeypatch, [])
    monkeypatch.setattr(svc, "process_serper_results_batch", llm.process_serper_results_batch)

    async def rate_limit(*args, **kwargs):
        raise ProviderError("rate_limited")

    monkeypatch.setattr(llm, "complete", rate_limit)
    assert await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 2}) == []
    req = await _status(request_row)
    assert req["status"] == "Failed"
    assert req["result_summary"] == {
        "outcome": "failed", "requested": 2, "accepted": 0, "needs_review": 0, "excluded": 0,
        "reason_codes": ["provider_rate_limited"],
    }


@pytest.mark.parametrize(("status", "message"), [
    (429, "Too many requests"),
    (400, "Not enough credits. Please add credits."),
])
async def test_partial_run_persists_lead_and_search_failure(request_row, monkeypatch, status, message):
    import httpx

    fetch_all = svc._fetch_all_serper_results
    _mock_pipeline(monkeypatch, [{"company_name": "Acme", "website": "https://acme.test", "match_score": 82}])
    monkeypatch.setattr(svc, "_fetch_all_serper_results", fetch_all)

    async def search(query):
        if query == "q1":
            return {"organic": [{"link": "https://acme.test", "title": "Acme"}]}
        req = httpx.Request("POST", "https://search.test")
        raise httpx.HTTPStatusError("fixture", request=req,
                                    response=httpx.Response(status, request=req, json={"message": message}))

    monkeypatch.setattr(svc, "fetch_leads_from_serper", search)
    await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 3})
    assert len(await TABLES["leads"].find()) == 1
    req = await _status(request_row)
    assert req["status"] == "Completed"
    summary = req["result_summary"]
    assert summary["outcome"] == "partial" and summary["accepted"] == 1
    assert "provider_rate_limited" in summary["reason_codes"]
    first = await svc.get_request_status_summary(request_row, "u1")
    second = await svc.get_request_status_summary(request_row, "u1")
    assert first["result_summary"] == second["result_summary"] == summary


async def test_budget_stop_preserves_a_company_saved_before_a_worker_restart(request_row, monkeypatch):
    from app import usage

    await svc.save_enriched_leads_to_db(request_row, "u1", [{
        "company_name": "Acme", "source_url": "https://acme.test", "match_score": 82,
        "qualification_status": "accepted",
    }])
    _mock_pipeline(monkeypatch, [])

    async def exhausted(*_args):
        raise usage.BudgetExceeded("No more calls")

    monkeypatch.setattr(svc, "_generate_and_store_queries", exhausted)
    await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 2})
    req = await _status(request_row)
    assert req["status"] == "Completed"
    assert req["result_summary"]["outcome"] == "partial"
    assert req["result_summary"]["accepted"] == 1
    assert req["result_summary"]["reason_codes"] == ["budget_exhausted"]


@pytest.mark.parametrize("location, expected", [("London, UK", "excluded"), (None, "needs_review")])
async def test_required_location_filters_before_people(request_row, monkeypatch, location, expected):
    lead = {"company_name": "Acme", "website": "https://acme.test", "location": location, "match_score": 82,
            "provenance": {"location": {"evidence_status": "observed"}} if location else {}}
    _mock_pipeline(monkeypatch, [lead])

    async def no_contacts(items, *_args):
        assert items == []
        return items

    monkeypatch.setattr(svc, "_enrich_leads_with_decision_makers", no_contacts)
    await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 1,
                                            "icp_dimensions": {"required_location": "Canada"}})
    summary = (await _status(request_row))["result_summary"]
    assert summary[expected] == 1 and summary["accepted"] == 0


async def test_company_extraction_grounds_claims_and_redacts_contact_markers(monkeypatch):
    from app.services import llm

    async def model(**kwargs):
        assert "quarry-private@example.test" not in kwargs["user_prompt"]
        return {"company_name": "Acme Robotics", "employee_size_estimate": "100-200", "match_score": 83,
                "evidence": {"company_name": {"page": 0, "excerpt": "Acme Robotics builds industrial robots."},
                             "employee_size_estimate": {"page": 0, "excerpt": "Acme Robotics builds industrial robots."}}}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    text = "Acme Robotics builds industrial robots.\nContact quarry-private@example.test"
    rows = await llm.extract_leads_from_pages([{"url": "https://acme.test", "text": text,
        "evidence_pages": [{"url": "https://acme.test/about", "text": text, "structured": {}}]}], {})
    assert rows[0]["company_name"] == "Acme Robotics"
    assert not rows[0].get("employee_size_estimate")
    evidence = rows[0]["provenance"]["company_name"]
    assert evidence["source_url"] == "https://acme.test/about"
    assert evidence["evidence_status"] == "observed"


async def test_malformed_ai_output_does_not_log_response_text(monkeypatch, caplog):
    from app.services import llm

    async def complete(*args, **kwargs):
        return "```json\n{quarry-secret-marker}\n```"

    monkeypatch.setattr(llm, "complete", complete)
    with pytest.raises(llm.LLMCompletionError):
        await llm._llm_json_completion(model="fast", system_prompt="system", user_prompt="prompt", raise_on_error=True)
    assert "quarry-secret-marker" not in caplog.text


@pytest.mark.parametrize("model_id, structured", [("gpt-4o-mini", True), ("o3", False)])
async def test_provider_request_uses_reviewed_capabilities_and_validates_output(monkeypatch, model_id, structured):
    import json

    import httpx

    from app.services import ai_providers, llm

    async def handler(request):
        body = json.loads(request.content)
        if structured:
            fmt = body["response_format"]
            assert fmt["json_schema"]["schema"]["required"] == ["results"]
            assert fmt["json_schema"]["strict"] is True
        else:
            assert "temperature" not in body and "response_format" not in body
            assert body["max_completion_tokens"] > 0
        return httpx.Response(200, json={"choices": [{"message": {"content":
            '{"results": [{"id": 0, "site_type": "invalid"}]}'}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async def complete(*args, **kwargs):
            return await ai_providers.generate("openai", "fixture-key", model_id, *args[1:], client=client, **kwargs)

        monkeypatch.setattr(llm, "complete", complete)
        _, _, reasons = await llm.process_serper_results_batch([{"url": "https://acme.test"}])
        assert reasons == ["invalid_model_output"]


async def test_pipeline_excludes_papers_and_weak_company_matches(request_row, monkeypatch):
    candidates = [
        {"title": "Research paper", "url": "https://publisher.test/paper.pdf?download=1"},
        {"title": "Course", "url": "https://training.test/courses/data-engineering/"},
        {"title": "Buyer", "url": "https://buyer.test"},
    ]
    extracted = [
        {"company_name": "Journal", "website": "https://publisher.test", "page_url": candidates[0]["url"], "match_score": 90},
        {"company_name": "Weak match", "website": "https://weak.test", "match_score": 35},
        {"company_name": "Buyer", "website": "https://buyer.test", "match_score": 80},
    ]
    _mock_pipeline(monkeypatch, extracted, serper=candidates)

    assert svc._deduplicate_urls(candidates) == candidates[-1:]
    results = await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 3})
    assert [lead["company_name"] for lead in results] == ["Buyer"]
    assert [lead["title"] for lead in await TABLES["leads"].find()] == ["Buyer"]


async def test_pipeline_keeps_company_without_inventing_a_contact(monkeypatch):
    async def no_search_results(_query):
        return {"organic": []}

    monkeypatch.setattr(svc, "fetch_leads_from_serper", no_search_results)
    leads = [{"company_name": "Acme", "website": "https://acme.test", "email": "contact@acme.test"}]
    result = await svc._enrich_leads_with_decision_makers(leads, {"ideal_lead_profile": "Decision Maker Titles: CTO"}, "r1")
    assert result[0]["decision_makers"] == []
    assert result[0]["email"] == "contact@acme.test"


async def test_decision_maker_name_and_title_must_appear_in_linked_profile_result(monkeypatch):
    from app.services import llm

    url = "https://www.linkedin.com/in/sam-patel/"
    async def extract(**_kwargs):
        return {"decision_makers": [
            {"name": "Sam Patel", "title": "Director of Analytics", "linkedin_url": url},
            {"name": "Sam Patel", "title": "CTO", "linkedin_url": url},
            {"name": "Sam Patel", "title": "Director of Analytics", "linkedin_url": url + "other"},
        ]}

    monkeypatch.setattr(llm, "_llm_json_completion", extract)
    contacts = await llm.extract_decision_makers_from_serper(
        [{"link": url, "title": "Sam Patel - Director of Analytics at Acme"}], "Acme",
    )
    assert [(contact["title"], contact["linkedin_url"]) for contact in contacts] == [("Director of Analytics", url)]


def test_competitors_are_close_substitutes_and_unique_by_company():
    from app.services.product_similarity import qualified_competitors

    candidates = [
        {"url": "https://vendor.test/news/announcement", "match_score": 95, "reason": "Announcement"},
        {"url": "https://vendor.test/services", "match_score": 90, "reason": "Same buyer and service"},
        {"url": "https://www.vendor.test/", "match_score": 85, "reason": "Same vendor"},
        {"url": "https://tool.test/", "match_score": 65, "reason": "Adjacent software"},
    ]
    assert qualified_competitors(candidates) == [candidates[1]]


async def test_icp_filter_applied_only_when_enabled(request_row, monkeypatch):
    from app.core.config import settings

    low = {"company_name": "Low", "website": "https://low.test", "source_url": "https://low.test", "match_score": "58"}
    _mock_pipeline(monkeypatch, [low])
    await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 1})
    assert len(await TABLES["leads"].find()) == 1  # default: non-destructive

    await TABLES["leads"].delete_where()
    monkeypatch.setattr(settings, "ICP_FILTER_ENABLED", True)
    monkeypatch.setattr(svc, "ICP_SCORE_THRESHOLD", 60)
    await svc.run_lead_pipeline(request_row, {"user_id": "u1", "num_leads": 1})
    assert len(await TABLES["leads"].find()) == 0


async def test_background_wrapper_marks_request_failed_on_crash(request_row, monkeypatch):
    from app.core.security_crypto import encrypt_secret
    await TABLES['users'].insert({'_id': 'u1', 'ai_connection': {'provider': 'groq', 'key_encrypted': encrypt_secret('test-owner-key'), 'primary_model': 'test-chat'}})
    async def explode(rid, payload):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(svc, "run_lead_pipeline", explode)
    await svc.run_pipeline_background(request_row, {}, "u1")
    req = await _status(request_row)
    assert req["status"] == "Failed" and "RuntimeError" in req["failure_reason"]


# ── job handlers ─────────────────────────────────────────────────────────────

async def test_discovery_resume_reuses_paid_query_batch(request_row, monkeypatch):
    calls = []

    async def generate(payload):
        calls.append(payload)
        return ["initial query" if not payload.get("_extra_queries_round") else "additional query"]

    monkeypatch.setattr(svc, "generate_sales_queries", generate)
    payload = {"user_id": "u1"}
    additional = {**payload, "_extra_queries_round": 1}
    assert await svc._generate_and_store_queries(request_row, payload) == ["initial query"]
    assert await svc._generate_and_store_queries(request_row, additional) == ["additional query"]
    assert await svc._generate_and_store_queries(request_row, payload) == ["initial query"]
    assert await svc._generate_and_store_queries(request_row, additional) == ["additional query"]
    assert len(calls) == 2
    assert (await _status(request_row))["queries"] == ["initial query", "additional query"]


async def test_pipeline_job_handler_runs_and_fails_permanently_on_failed_request(request_row, monkeypatch):
    async def key(uid):
        return "serper-key"

    monkeypatch.setattr(pipeline_jobs, "get_user_serper_key", key)
    calls = []

    async def fake_bg(rid, payload, uid, k=None):
        calls.append((rid, uid, k))
        await svc.update_request_status(rid, "Completed")

    monkeypatch.setattr(svc, "run_pipeline_background", fake_bg)
    result = await pipeline_jobs.handle_pipeline_run(
        {"request_id": request_row, "pipeline_payload": {}, "product_desc": "", "user_id": "u1"}
    )
    assert result["request_status"] == "Completed" and calls == [(request_row, "u1", "serper-key")]

    resumed = await pipeline_jobs.handle_pipeline_run({"request_id": request_row, "user_id": "u1"})
    assert resumed == result and len(calls) == 1
    await svc.update_request_status(request_row, "Pending")

    async def fake_fail(rid, payload, uid, k=None):
        await svc.update_request_status(rid, "Failed", failure_reason="no results")

    monkeypatch.setattr(svc, "run_pipeline_background", fake_fail)
    with pytest.raises(jobs.PermanentJobError, match="no results"):
        await pipeline_jobs.handle_pipeline_run(
            {"request_id": request_row, "pipeline_payload": {}, "product_desc": "", "user_id": "u1"}
        )


async def test_pipeline_job_requires_serper_key_and_existing_request(request_row, monkeypatch):
    async def nokey(uid):
        return None

    monkeypatch.setattr(pipeline_jobs, "get_user_serper_key", nokey)
    with pytest.raises(jobs.PermanentJobError, match="Serper"):
        await pipeline_jobs.handle_pipeline_run({"request_id": request_row, "user_id": "u1"})


async def test_resumed_job_resets_stale_failed_status(request_row, monkeypatch):
    async def key(uid):
        return "k"

    monkeypatch.setattr(pipeline_jobs, "get_user_serper_key", key)
    await svc.update_request_status(request_row, "Failed", failure_reason="interrupted")
    seen = {}

    async def fake_bg(rid, payload, uid, k=None):
        seen["status"] = (await _status(rid))["status"]
        await svc.update_request_status(rid, "Completed")

    monkeypatch.setattr(svc, "run_pipeline_background", fake_bg)
    await pipeline_jobs.handle_pipeline_run({"request_id": request_row, "user_id": "u1"})
    assert seen["status"] == "Pending"


async def test_pending_pipeline_request_ids_excluded_from_orphan_sweep(request_row):
    from app.db.requests import fail_orphaned_requests

    await jobs.enqueue(pipeline_jobs.PIPELINE_RUN, {"request_id": request_row, "user_id": "u1"}, owner_id="u1")
    keep = await pipeline_jobs.pending_pipeline_request_ids()
    assert keep == {request_row}
    assert await fail_orphaned_requests(exclude_ids=keep) == 0
    assert (await _status(request_row))["status"] == "Pending"
    assert await fail_orphaned_requests() == 1


async def test_launch_reports_queue_failure_and_clears_pending_status(request_row, monkeypatch):
    from fastapi import HTTPException

    from app.api import request_intake
    from app.db.requests import admit_pipeline_run

    async def broken(*a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr(request_intake.jobs, "enqueue", broken)
    with pytest.raises(HTTPException) as error:
        await request_intake._launch_durable("u1", request_row, "pipeline.run", {}, estimate={})
    assert error.value.status_code == 503
    assert (await _status(request_row))["status"] == "Failed"
    assert await admit_pipeline_run({"title": "Retry"}, "u1", request_row, 1) == request_row
    assert (await _status(request_row))["status"] == "Pending"


async def test_retry_lead_enrichment_clears_failure_marker(request_row, monkeypatch):
    lead_id = await TABLES["leads"].insert({
        "request_id": request_row, "user_id": "u1", "url": "https://acme.test", "title": "Acme",
        "enrichment_status": "enriched", "enrichment_failed": True, "enrichment_failure_reason": "down",
        "match_score": 0.0,
    })

    async def scrape(items, ctx, rid, uid):
        return [{"company_name": "Acme", "website": "https://acme.test", "source_url": "https://acme.test",
                 "match_score": "70"}]

    monkeypatch.setattr(svc, "_scrape_and_extract", scrape)
    res = await svc.retry_lead_enrichment(lead_id, "u1")
    assert res["enrichment_failed"] is False
    row = await TABLES["leads"].get(_id=lead_id)
    assert row["enrichment_failed"] is False and row["match_score"] == 70.0
    assert len(await TABLES["leads"].find()) == 1  # updated in place, not duplicated


async def test_retry_lead_enrichment_unknown_or_foreign_lead(request_row):
    with pytest.raises(LookupError):
        await svc.retry_lead_enrichment("missing", "u1")
