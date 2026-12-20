"""Research regressions exercised with local HTML and recorded-shape provider responses."""

from unittest.mock import AsyncMock

import pytest

from app.core.discovery_quality import is_decision_maker_title
from app.db.models import TABLES
from app.services import leads, llm


def company_page(text):
    return {"url": "https://delta.test", "evidence_pages": [{
        "url": "https://delta.test/about", "structured": {"company_name": "Delta"}, "text": text,
    }]}


async def test_buyer_criteria_survive_long_seller_intro(monkeypatch):
    model = AsyncMock(return_value={"match_score": 95, "evidence": {}})
    monkeypatch.setattr(llm, "_llm_json_completion", model)
    await llm._extract_grounded_company(company_page("We operate mills."), {
        "ideal_lead_profile": "Product Name: " + "Long seller pitch " * 30,
        "icp_dimensions": {"firmographic": {"value": "Textile mills in Gujarat"},
                           "buying_signals": "New weaving lines"},
        "product_intake": {"exclude_list": "Consultancies"},
    })
    prompt = model.await_args.kwargs["user_prompt"]
    for text in ("Textile mills in Gujarat", "New weaving lines", "Consultancies"):
        assert text in prompt


@pytest.mark.parametrize("fit,quote,reason", [
    (None, None, "buyer_fit_unconfirmed"),
    ("buyer", "We manufacture fabrics for export.", "buyer_fit_unconfirmed"),
    ("buyer", "Delta", "buyer_fit_unconfirmed"),
    ("buyer", "Our customers operate textile mills.", "buyer_fit_unconfirmed"),
    ("non_buyer", None, "not_a_buyer"),
    ("buyer", "We operate three textile mills in Gujarat.", None),
])
async def test_score_without_evidence_of_buyer_operations_never_qualifies(monkeypatch, fit, quote, reason):
    page = company_page("Delta\nOur customers operate textile mills.\nWe operate three textile mills in Gujarat.")
    answer = {"match_score": 99, "buyer_fit": fit, "evidence": {"buyer_fit": {"page": 0, "excerpt": quote}}}
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value=answer))
    row = await llm._extract_grounded_company(page, {"icp_dimensions": {"firmographic": "Textile mills"}})
    assert row.get("qualification_reason") == reason
    if reason is None:
        assert quote in row["match_explanation"]
        assert row["provenance"]["buyer_fit"]["source_url"] == "https://delta.test/about"


@pytest.mark.parametrize("title,role,expected", [
    ("Procurement Head", "Head of Procurement", True),
    ("Director, Operations", "Operations Director", True),
    ("VP of Engineering", "Vice President of Engineering", True),
    ("Sales Director", "Operations Director", False),
    ("Executive Assistant to Director of Operations", "Operations Director", False),
    ("Former Procurement Head", "Head of Procurement", False),
])
def test_role_word_order_keeps_function_and_seniority(title, role, expected):
    assert is_decision_maker_title(title, [role]) is expected


async def test_role_parser_ignores_prose_and_preserves_compound_titles(monkeypatch):
    profile = "Product Name: Automation\nTEAM STRUCTURE:\n• Decision makers typically lead procurement at mills."
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value={"roles": ["Procurement Manager"]}))
    assert await llm.extract_target_outreach_roles(profile) == ["Procurement Manager"]
    assert await llm.extract_target_outreach_roles("Decision Makers: Head of Research and Development, CTO") == [
        "Head of Research and Development", "CTO",
    ]


async def test_qualified_company_gets_only_current_named_buyer_in_saved_results(db, monkeypatch):
    rid = await TABLES["requests"].insert({
        "user_id": "owner", "title": "Looms", "status": "Pending", "research_mode": "standard",
        "target_roles": ["Head of Procurement"],
    })
    companies = ["consultant", "unclear", "delta"]
    calls = []

    async def search(query):
        if "linkedin.com/in" not in query:
            return {"organic": [{"link": f"https://{name}.test", "title": name} for name in companies]}
        calls.append(query)
        return {"organic": [
            {"link": "https://in.linkedin.com/in/alex-lee", "title": "Alex Lee - Procurement Head at Delta"},
            {"link": "https://www.linkedin.com/in/alex-lee/", "title": "Alex Lee - Procurement Head at Delta"},
            {"link": "https://linkedin.com/in/ex", "title": "Sam Test - Former Procurement Head at Delta"},
            {"link": "https://linkedin.com/in/other", "title": "Jess Test - Procurement Head at Delta Labs"},
        ]}

    async def scrape(url, **kwargs):
        name = url.split("//")[1].split(".")[0]
        return "", {"evidence_pages": [{"url": url, "structured": {"company_name": name.title()},
                                        "text": "We operate textile mills in Gujarat."}]}

    async def model(**params):
        purpose = params.get("purpose")
        if purpose == "search_queries":
            return {"queries": ["textile mills Gujarat", "weaving India"]}
        if purpose == "classification":
            return {"results": [{"id": i, "site_type": "standalone"} for i in range(3)]}
        if purpose == "company_qualification":
            prompt = params["user_prompt"]
            fit = "non_buyer" if "consultant.test" in prompt else "uncertain" if "unclear.test" in prompt else "buyer"
            return {"match_score": 96, "buyer_fit": fit,
                    "evidence": {"buyer_fit": {"page": 0, "excerpt": "We operate textile mills in Gujarat."}}}
        return {"decision_makers": []}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    monkeypatch.setattr(leads, "fetch_leads_from_serper", search)
    monkeypatch.setattr(leads, "scrape_url_with_discovery", scrape)
    await leads.run_lead_pipeline(rid, {
        "user_id": "owner", "title": "Looms", "num_leads": 1, "research_mode": "standard",
        "icp_dimensions": {"target_roles": ["Head of Procurement"], "firmographic": "Textile mills"},
    })
    results = await leads.get_leads_for_request(rid, "owner")
    assert [(row["company_name"], row["qualification_status"]) for row in results["leads"]] == [
        ("Delta", "accepted"), ("Unclear", "needs_review"),
    ]
    assert len(calls) == 1 and '"Delta"' in calls[0]
    people = await leads.get_decision_makers_service(rid, "owner")
    assert [(dm["name"], dm["title"], dm["company_name"]) for dm in people["decision_makers"]] == [
        ("Alex Lee", "Procurement Head", "Delta"),
    ]


async def test_people_provider_failure_is_not_a_successful_empty_lookup(monkeypatch):
    monkeypatch.setattr(llm, "complete", AsyncMock(return_value="invalid response"))
    with pytest.raises(llm.LLMCompletionError):
        await llm.extract_decision_makers_from_serper(
            [{"link": "https://linkedin.com/in/test", "title": "Alex Lee - Delta"}], "Delta",
        )


def test_job_boards_and_vendor_case_studies_are_not_company_candidates():
    urls = ["jobs.nvidia.com", "careers.icf.com", "gh.wd1.myworkdayjobs.com", "search.jobs.barclays",
            "apply.hp.com", "jobdetails.nestle.com", "example.pinpointhq.com", "inderscienceonline.com",
            "vendor.test/customer-stories/mills", "vendor.test/case-studies/helping-banks",
            "timesofindia.indiatimes.com", "enterprise.test/press-releases/ai-launch", "bank.test"]
    rows = leads._deduplicate_urls([{"url": "https://" + url} for url in urls])
    assert [r["url"] for r in rows] == ["https://enterprise.test/press-releases/ai-launch", "https://bank.test"]


async def test_discard_irrelevant_results_instead_of_expanding_them(monkeypatch):
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value={
        "results": [{"id": 0, "site_type": "irrelevant"}, {"id": 1, "site_type": "standalone"}],
    }))
    companies, directories, errors = await llm.process_serper_results_batch([
        {"url": "https://publisher.test/whitepaper"}, {"url": "https://bank.test"},
    ])
    assert [row["url"] for row in companies] == ["https://bank.test"]
    assert not directories and not errors


async def test_generated_team_instructions_are_not_job_titles_or_read_filters(monkeypatch):
    profile = ("TEAM STRUCTURE:\n• Engage leaders responsible for enterprise AI, data, and technology strategy\n"
               "• Confirm the executive sponsor and procurement decision-makers")
    assert llm.extract_explicit_decision_maker_roles_from_icp(profile) == []
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value={"roles": ["Chief Data Officer"]}))
    assert await llm.extract_target_outreach_roles(profile) == ["Chief Data Officer"]
    assert is_decision_maker_title("CDO", ["Chief Data Officer"])


async def test_throttle_stops_backlog_and_does_not_consume_contact_or_signal_budget(db, monkeypatch):
    rid = await TABLES["requests"].insert({"user_id": "owner", "title": "Looms", "status": "Pending"})
    monkeypatch.setattr(leads, "_generate_and_store_queries", AsyncMock(return_value=["mills"]))
    items = [{"url": f"https://company{i}.test"} for i in range(30)]
    monkeypatch.setattr(leads, "_fetch_all_serper_results", AsyncMock(return_value=(items, [])))
    monkeypatch.setattr(leads, "process_serper_results_batch", AsyncMock(return_value=(items, [], [])))
    processed = []

    async def extract(batch, *args):
        processed.extend(batch)
        return [{"website": r["url"], "company_name": "Mill", "enrichment_failed": True,
                 "enrichment_failure_code": "provider_rate_limited"} for r in batch]

    monkeypatch.setattr(leads, "_scrape_and_extract", extract)
    await leads.run_lead_pipeline(rid, {"user_id": "owner", "title": "Looms", "num_leads": 10, "research_mode": "deep"})
    result = (await TABLES["requests"].get(_id=rid))["result_summary"]
    assert result["reason_codes"] == ["provider_rate_limited"]
    assert 0 < result["needs_review"] == len(processed) <= 3


async def test_people_rate_limit_marks_lookup_incomplete_and_preserves_company(db, monkeypatch):
    rid = await TABLES["requests"].insert({"user_id": "owner", "title": "Looms", "status": "Pending"})
    monkeypatch.setattr(leads, "_resolve_company", AsyncMock(return_value={
        "website": "https://delta.test", "company_name": "Delta", "company_origin": "provided",
        "qualification_status": "accepted",
    }))
    monkeypatch.setattr(leads, "fetch_leads_from_serper", AsyncMock(return_value={"organic": [
        {"title": "Alex Lee | Delta", "link": "https://linkedin.com/in/alex"},
    ]}))
    from app.services.ai_providers import ProviderError
    monkeypatch.setattr(llm, "complete", AsyncMock(side_effect=ProviderError("rate_limited")))
    await leads.run_direct_companies_pipeline(rid, ["delta.test"], ["CTO"], "owner")
    saved = (await TABLES["requests"].get(_id=rid))["result_summary"]
    assert saved["accepted"] == 1 and saved["enrichment"]["pending_stages"] == ["people"]
    assert saved["reason_codes"] == ["provider_rate_limited"]
    result = await leads.get_leads_for_request(rid, "owner")
    assert result["leads"][0]["people_status"] == "incomplete"


async def test_official_leadership_fallback_keeps_distinct_people_and_sources(db, monkeypatch):
    rid = await TABLES["requests"].insert({"user_id": "owner", "title": "Looms", "status": "Pending"})
    monkeypatch.setattr(leads, "_resolve_company", AsyncMock(return_value={
        "website": "https://delta.test", "company_name": "Delta Private Limited", "company_origin": "provided",
        "qualification_status": "accepted",
    }))
    results = [
        {"title": "Priya Shah - Chief Information Officer | Delta", "link": "https://delta.test/leadership/priya"},
        {"title": "Lee Thomas | Delta", "link": "https://delta.test/management/lee",
         "snippet": "Lee Thomas is the Chief Technology Officer at Delta."},
        {"title": "Tyler Doe - CTO | Delta", "link": "https://delta.test.evil.test/team/tyler"},
        {"title": "Sara Doe - Former CIO | Delta", "link": "https://delta.test/team/sara"},
        {"title": "Kate Fox - CTO | Delta", "link": "https://delta.test/blog/interview"},
    ]

    async def search(query):
        return {"organic": results if query.startswith("site:delta.test ") else []}

    monkeypatch.setattr(leads, "fetch_leads_from_serper", search)
    await leads.run_direct_companies_pipeline(rid, ["delta.test"], ["CIO", "CTO"], "owner")
    people = (await leads.get_decision_makers_service(rid, "owner"))["decision_makers"]
    assert {p["name"] for p in people} == {"Priya Shah", "Lee Thomas"}
    assert all(not p["linkedin_url"] for p in people)
    assert {p["provenance"]["title"]["source_url"] for p in people} == {
        "https://delta.test/leadership/priya", "https://delta.test/management/lee",
    }


async def test_contact_fallback_works_when_model_is_throttled(monkeypatch):
    from app.services.ai_providers import ProviderError

    monkeypatch.setattr(llm, "complete", AsyncMock(side_effect=ProviderError("rate_limited")))
    monkeypatch.setattr(leads, "fetch_leads_from_serper", AsyncMock(return_value={"organic": [
        {"title": "Priya Shah - Chief Information Officer at Delta", "link": "https://in.linkedin.com/in/priya"},
    ]}))
    row = {"website": "https://delta.test", "company_name": "Delta", "qualification_status": "accepted"}
    payload = {"ideal_lead_profile": "Enterprise data engineering, generative AI and MLOps initiatives"}
    result = await leads._enrich_leads_with_decision_makers([row], payload, "r")
    assert [p["name"] for p in result[0]["decision_makers"]] == ["Priya Shah"]


async def test_similarly_named_employer_does_not_pass_through_model(monkeypatch):
    profile = "https://linkedin.com/in/lee"
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value={
        "decision_makers": [{"name": "Lee Smith", "title": "CIO", "linkedin_url": profile}],
    }))
    assert await llm.extract_decision_makers_from_serper(
        [{"link": profile, "title": "Lee Smith - CIO at Delta Labs"}], "Delta", ["CIO"],
    ) == []


@pytest.mark.parametrize("snippet", ["Former CTO at Delta.", "Left Delta in 2024.", "CTO at Delta 2018–2021."])
async def test_profile_headline_cannot_override_evidence_that_employment_ended(snippet):
    people = await llm.extract_decision_makers_from_serper([{
        "title": "Jamie Chen - CTO at Delta", "link": "https://linkedin.com/in/jamie", "snippet": snippet,
    }], "Delta", ["CTO"], use_model=False)
    assert not people


def test_official_profile_must_not_claim_another_organizations_location():
    from bs4 import BeautifulSoup
    from app.services.scraper import _extract_json_ld

    document = BeautifulSoup("""<script type="application/ld+json">
      {"@graph":[{"@type":"Organization","name":"Delta","url":"https://delta.test"},
                 {"@type":"Organization","name":"Client","url":"https://client.test",
                  "address":{"addressLocality":"Pune","addressCountry":"India"}}]}
    </script>""", "html.parser")
    assert not _extract_json_ld(document, organizations_only=True).get("location")


@pytest.mark.parametrize("limited", [True, False])
async def test_competitors_wait_for_buyers_and_skip_after_throttling(db, monkeypatch, limited):
    import asyncio
    from app.api import request_intake

    rid = await TABLES["requests"].insert({"user_id": "owner", "title": "Looms", "status": "Pending"})
    order = []

    async def research(*args):
        await asyncio.sleep(0)
        order.append("buyers")
        await TABLES["requests"].update(rid, {"status": "Completed", "result_summary": {
            "reason_codes": ["provider_rate_limited"] if limited else [],
        }})

    async def competitors(*args):
        order.append("competitors")

    monkeypatch.setattr(request_intake, "run_pipeline_background", research)
    monkeypatch.setattr(request_intake.competitor_svc, "run_competitor_pipeline", competitors)
    await request_intake.run_parallel_pipelines.__wrapped__(rid, {}, "Looms", "owner", "test")
    assert order == (["buyers"] if limited else ["buyers", "competitors"])


async def test_selling_the_offering_is_not_evidence_of_purchasing_it(monkeypatch):
    quote = "We provide generative AI and data engineering services to banks."
    answer = {"buyer_fit": "buyer", "match_score": 88, "evidence": {"buyer_fit": {"page": 0, "excerpt": quote}}}
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value=answer))
    row = await llm._extract_grounded_company(company_page(quote), {
        "business_type": "Enterprise AI and data engineering services",
        "icp_dimensions": {"firmographic": "Banks in India"},
    })
    assert row.get("qualification_reason") == "buyer_fit_unconfirmed"


async def test_official_metadata_supplies_brand_and_location_without_shipping_claims(monkeypatch):
    from app.services import scraper

    html = """<html><script type="application/ld+json">
      {"@type":"Organization","name":"Delta","legalName":"Holding Private Limited","url":"https://delta.test",
       "address":{"addressLocality":"Pune","addressCountry":{"@type":"Country","name":"India"}}}
    </script><p>We operate textile mills in Gujarat.</p></html>"""
    monkeypatch.setattr(scraper, "_fetch_html", AsyncMock(return_value=(html, "https://delta.test")))
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value={
        "match_score": 90, "buyer_fit": "buyer",
        "evidence": {"buyer_fit": {"page": 0, "excerpt": "We operate textile mills in Gujarat."}},
    }))
    _, data = await scraper.scrape_url_with_discovery("https://delta.test", evidence=True)
    row = await llm._extract_grounded_company({"url": "https://delta.test", **data}, {})
    assert row["company_name"] == "Delta"
    assert row["location"] == "Pune, India"
    assert row["provenance"]["location"]["evidence_status"] == "observed"


async def test_visible_announcement_survives_large_navigation_and_duplicate_spans(monkeypatch):
    from app.services import scraper

    nav = '<li><a href="/section">Department and sector information</a></li>' * 115
    body = "<main><h1>Operations</h1><p><span>We deployed AI to monitor our own mills.</span></p></main>"
    url = "https://delta.test/press-release"
    monkeypatch.setattr(scraper, "_fetch_html", AsyncMock(return_value=(nav + body, url)))
    _, data = await scraper.scrape_url_with_discovery(url, evidence=True, homepage_only=True)
    assert data["evidence_pages"][0]["text"][:1600].count("We deployed AI to monitor our own mills.") == 1


async def test_empty_homepage_allows_only_guarded_same_site_result(monkeypatch):
    from app.services import scraper

    homepage = "https://delta.test"
    announcement = homepage + "/press-release"
    fetched = []

    async def fetch(client, url, timeout):
        fetched.append(url)
        return ("<p>We deployed AI across our plants.</p>" if url == announcement else ""), url

    monkeypatch.setattr(scraper, "_fetch_html", fetch)
    monkeypatch.setattr(scraper, "_wait_for_domain", AsyncMock())
    _, data = await scraper.scrape_url_with_discovery(homepage, evidence=True, preferred_url=announcement + "?id=7")
    assert [p["url"] for p in data.get("evidence_pages", [])] == [announcement]
    await scraper.scrape_url_with_discovery(homepage, evidence=True, preferred_url="https://other.test/newsroom")
    assert set(fetched) == {homepage, announcement}


async def test_matching_page_heading_precedes_boilerplate_in_bounded_evidence(monkeypatch):
    heading = "Delta expands its use of data science across textile plants"
    quote = "We deployed our own models to detect defects at three mills."
    page = company_page("Screen reader instructions. " * 82 + "\n" + heading + "\n" + quote)
    page["evidence_pages"][0]["structured"]["page_title"] = heading
    monkeypatch.setattr(llm, "_llm_json_completion", AsyncMock(return_value={
        "match_score": 86, "buyer_fit": "buyer", "evidence": {"buyer_fit": {"page": 0, "excerpt": quote}},
    }))
    row = await llm._extract_grounded_company(page, {"icp_dimensions": {"firmographic": "Textile mills"}})
    assert row.get("match_explanation") == quote


def test_platform_denylist_matches_hosts_and_never_url_substrings():
    urls = ["https://www.vertex.com", "https://bank.test/services?ref=linkedin.com", "https://help.bank.test",
            "https://in.linkedin.com/in/person", "https://www.google.co.in/search"]
    assert [row["url"] for row in leads._deduplicate_urls([{"url": url} for url in urls])] == urls[:2]
