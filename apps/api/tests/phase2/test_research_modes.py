"""Owner-scoped research modes and interrupted work, using temporary SQLite and synthetic providers."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app import usage
from app.core.config import settings
from app.core.security_crypto import encrypt_secret
from app.db.models import TABLES
from app.ops import database_status
from app.services import company_enrichment, leads, pipeline_jobs
from app.watch import signals
from app.watch.ports import ports


@pytest.fixture
async def request_id(db):
    return await TABLES["requests"].insert({"user_id": "owner", "status": "Pending", "title": "Testing"})


def configure_discovery(monkeypatch, count=1):
    candidates = [{"url": f"https://company-{idx}.test", "title": f"Company {idx}"} for idx in range(count)]
    monkeypatch.setattr(leads, "_generate_and_store_queries", AsyncMock(return_value=["synthetic"]))
    monkeypatch.setattr(leads, "_fetch_all_serper_results", AsyncMock(return_value=(candidates, [])))

    async def classify(items):
        return items, [], []

    async def scrape(items, *_):
        return [{"website": item["url"], "company_name": item["title"], "match_score": 90} for item in items]

    monkeypatch.setattr(leads, "process_serper_results_batch", classify)
    monkeypatch.setattr(leads, "_scrape_and_extract", scrape)


@pytest.mark.parametrize("mode", ["quick", "standard", "deep"])
async def test_discovery_skips_unrequested_work(monkeypatch, request_id, mode):
    configure_discovery(monkeypatch)
    monkeypatch.setattr(settings, "ENABLE_SIGNAL_ENRICHMENT", True)
    people, email, technology, market = (AsyncMock() for _ in range(4))
    monkeypatch.setattr(leads, "_enrich_leads_with_decision_makers", people)
    monkeypatch.setattr(leads, "_verify_lead_emails", email)
    monkeypatch.setattr(leads, "_attach_tech_stacks_to_leads", technology)
    monkeypatch.setattr(company_enrichment, "enrich_leads_with_market_signals", market)
    await leads.run_lead_pipeline(request_id, {
        "research_mode": mode, "user_id": "owner", "title": "Testing", "num_leads": 1,
    })
    assert people.await_count == email.await_count == int(mode != "quick")
    assert technology.await_count == market.await_count == int(mode == "deep")
    summary = (await TABLES["requests"].get(_id=request_id))["result_summary"]
    assert summary["research_mode"] == mode and summary["accepted"] == 1
    assert summary["enrichment"]["status"] == ("not_requested" if mode == "quick" else "complete")


async def test_standard_omits_post_search(monkeypatch):
    search = AsyncMock(return_value={"organic": []})
    monkeypatch.setattr(leads, "fetch_leads_from_serper", search)
    monkeypatch.setattr(leads, "extract_decision_makers_from_serper", AsyncMock(return_value=[
        {"name": "Toni Example", "title": "CTO"},
    ]))
    output = await leads._enrich_leads_with_decision_makers(
        [{"company_name": "Example"}], {"research_mode": "standard", "ideal_lead_profile": "Decision Makers: CTO"}, "r",
    )
    assert output[0]["decision_makers"][0]["name"] == "Toni Example"
    assert search.await_count == 1


async def test_restart_preserves_batches_and_completed_stages(monkeypatch, request_id):
    configure_discovery(monkeypatch, 11)
    payload = {"user_id": "owner", "num_leads": 11, "research_mode": "standard", "title": "Testing"}
    scrape = leads._scrape_and_extract

    async def interruption(items, *args):
        if any(item["title"] == "Company 10" for item in items):
            raise asyncio.CancelledError
        return await scrape(items, *args)

    monkeypatch.setattr(leads, "_scrape_and_extract", interruption)
    with pytest.raises(asyncio.CancelledError):
        await leads.run_lead_pipeline(request_id, payload)
    assert len(await TABLES["leads"].find()) == 9
    monkeypatch.setattr(leads, "_scrape_and_extract", scrape)
    people = AsyncMock()
    monkeypatch.setattr(leads, "_enrich_leads_with_decision_makers", people)
    monkeypatch.setattr(leads, "_verify_lead_emails", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await leads.run_lead_pipeline(request_id, payload)
    assert people.await_count == 4
    email = AsyncMock()
    monkeypatch.setattr(leads, "_verify_lead_emails", email)
    await leads.run_lead_pipeline(request_id, payload)
    assert people.await_count == 4 and email.await_count == 2
    assert len(await TABLES["leads"].find()) == 11
    result = (await TABLES["requests"].get(_id=request_id))["result_summary"]
    assert result["enrichment"] == {"completed": 11, "total": 11, "pending_stages": [], "status": "complete"}


async def test_deep_restarts_post_search_without_repeating_buyer_lookup(monkeypatch, request_id):
    configure_discovery(monkeypatch)
    payload = {"user_id": "owner", "num_leads": 1, "research_mode": "deep", "title": "Testing",
               "icp_dimensions": {"target_roles": ["CTO"]}}
    monkeypatch.setattr(settings, "ENABLE_SIGNAL_ENRICHMENT", False)
    monkeypatch.setattr(leads, "_verify_lead_emails", AsyncMock())
    monkeypatch.setattr(leads, "_attach_tech_stacks_to_leads", AsyncMock())
    monkeypatch.setattr(leads, "fetch_leads_from_serper", AsyncMock(return_value={"organic": []}))
    people = AsyncMock(return_value=[{
        "name": "Alex Test", "title": "CTO", "linkedin_url": "https://www.linkedin.com/in/alex-fixture",
    }])
    monkeypatch.setattr(leads, "extract_decision_makers_from_serper", people)
    posts = AsyncMock(side_effect=[asyncio.CancelledError, {"recent_activity_summary": "New plant"}])
    monkeypatch.setattr(leads, "summarize_linkedin_posts_from_serper", posts)
    with pytest.raises(asyncio.CancelledError):
        await leads.run_lead_pipeline(request_id, payload)
    (buyer,) = await TABLES["decision_makers"].find()
    assert buyer["name"] == "Alex Test" and not buyer["recent_activity_summary"]
    await TABLES["decision_makers"].update(buyer["_id"], {"email": "alex@example.test"})
    await leads.run_lead_pipeline(request_id, payload)
    (updated,) = await TABLES["decision_makers"].find()
    assert updated["_id"] == buyer["_id"] and updated["email"] == "alex@example.test"
    assert updated["recent_activity_summary"] == "New plant"
    assert people.await_count == 1 and posts.await_count == 2
    assert (await TABLES["requests"].get(_id=request_id))["result_summary"]["enrichment"]["status"] == "complete"


async def test_direct_skips_review_and_reports_contact_failure(monkeypatch, request_id):
    async def resolve(domain):
        return {"website": f"https://{domain}", "company_name": domain, "company_origin": "provided",
                "qualification_status": "accepted" if domain == "one.test" else "needs_review"}

    monkeypatch.setattr(leads, "_resolve_company", resolve)
    people = AsyncMock(side_effect=RuntimeError("provider down"))
    monkeypatch.setattr(leads, "_enrich_leads_with_decision_makers", people)
    await leads.run_direct_companies_pipeline(request_id, ["one.test", "two.test"], [], "owner", "standard")
    assert [row["company_name"] for row in people.await_args.args[0]] == ["one.test"]
    result = (await TABLES["requests"].get(_id=request_id))["result_summary"]
    assert result["accepted"] == result["needs_review"] == 1
    assert result["enrichment"]["pending_stages"] == ["people"]
    assert result["enrichment"]["status"] == "partial"


async def test_direct_launch_and_estimate(api, signup, monkeypatch):
    headers, uid = await signup()
    await TABLES["users"].update(uid, {"serper_api_key_encrypted": encrypt_secret("test")})
    monkeypatch.setattr("app.api.request_intake.require_connection", lambda: None)
    estimates = []
    for mode in ["quick", "standard", "deep"]:
        estimate = await api.post("/api/usage/estimate", headers=headers, json={"research_mode": mode, "direct": True})
        assert estimate.json()["research_mode"] == mode
        estimates.append(estimate.json()["search_calls"])
    assert estimates[0] < estimates[1] < estimates[2]
    for mode in ["quick", "standard", "deep"]:
        body = {"companies": ["one.test"]}
        if mode != "standard":
            body["research_mode"] = mode
        response = await api.post("/api/requests/launch-direct", headers=headers, json=body)
        assert response.status_code == 202
        rid = response.json()["request_id"]
        assert (await TABLES["requests"].get(_id=rid))["research_mode"] == mode
        assert any(job["payload"]["research_mode"] == mode for job in await TABLES["jobs"].find())
    bad = await api.post("/api/usage/estimate", headers=headers, json={"research_mode": "invalid"})
    assert bad.status_code == 422


async def test_forecast_excluded_and_retry_metered(db, monkeypatch, tmp_path):
    await usage.begin_run("owner", "run", usage.estimate_run(5))
    assert (await usage.get_summary("owner"))["search_calls"] == 0
    assert database_status(tmp_path / "test.db")["provider_usage_last_24h"]["estimated_cost_usd"] == 0

    async def retry(*args):
        await usage.reserve("llm")
        return {}

    monkeypatch.setattr(leads, "retry_lead_enrichment", retry)
    await pipeline_jobs.handle_lead_retry_enrichment({"user_id": "owner", "lead_id": "one"})
    assert (await usage.get_summary("owner"))["llm_calls"] == 1


async def test_retry_keeps_required_activity(request_id, monkeypatch):
    from app.db.icp_profiles import upsert_icp_profile

    await upsert_icp_profile(request_id, {"required_activity": "manufacturer"})
    lid = await TABLES["leads"].insert({"request_id": request_id, "user_id": "owner", "url": "https://pump.test"})
    monkeypatch.setattr(leads, "_scrape_and_extract", AsyncMock(return_value=[
        {"company_name": "Pump", "website": "https://pump.test", "match_score": 99},
    ]))
    await leads.retry_lead_enrichment(lid, "owner")
    assert (await TABLES["leads"].get(_id=lid))["qualification_reason"] == "required_activity_unconfirmed"


async def test_watch_rotates_and_does_not_charge_without_opt_in(api, signup, monkeypatch):
    headers, uid = await signup()
    monkeypatch.setattr(signals, "MAX_DOMAINS_PER_SCAN", 2)
    for i in range(3):
        await TABLES["leads"].insert({"user_id": uid, "url": f"https://example{i}.test"})
    tech = AsyncMock(return_value=["Python"])
    monkeypatch.setattr(ports.tech, "detect", tech)
    for _ in range(2):
        scan = await signals.scan_user(uid, kinds=("tech",))
        assert scan["scan"]["eligible_domains"] == 3 and scan["domains"] == 2
    assert len({call.args[0] for call in tech.await_args_list}) == 3
    monkeypatch.setattr(signals, "MAX_DOMAINS_PER_SCAN", 3)
    monkeypatch.setattr(settings, "MAX_MONTHLY_LLM_CALLS_PER_USER", 1)
    calls = []

    async def classify(**kwargs):
        await usage.reserve("llm")
        calls.append(kwargs)
        return {"labels": ["funding"]}

    monkeypatch.setattr("app.services.llm._llm_json_completion", classify)
    for step in range(3):
        if step == 2:
            response = await api.put("/api/watch/preferences", headers=headers, json={"ai_news_enabled": True})
            assert response.status_code == 200
        xml = f"<rss><channel><item><title>Example raises funding</title><link>https://news.test/{step}</link></item></channel></rss>"
        monkeypatch.setattr(ports.feeds, "get_xml", AsyncMock(return_value=xml))
        await signals.scan_user(uid, kinds=("funding",))
        assert len(calls) == int(step == 2)
    assert (await usage.get_summary(uid))["llm_calls"] == 1
