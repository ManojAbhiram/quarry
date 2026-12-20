"""Offline regression cases for company and contact identity."""

import pytest

from app.core.company_evidence import activity_evidence
from app.core.discovery_quality import is_decision_maker_title, required_criterion_reason
from app.db.models import TABLES
from app.services import leads, llm, scraper


@pytest.mark.parametrize("actual,wanted", [
    ("Austin, U.S.A.", "United States"), ("Bengaluru, India", "Bangalore"),
    ("London, United Kingdom", "U.K."), ("San Diego, United States of America", "US"),
    ("Pune, India", "IN"), ("Perth, Australia", "AU"), ("IN", "India"),
])
def test_location_aliases_need_observed_values(actual, wanted):
    row = {"location": actual}
    assert required_criterion_reason(row, {"required_location": wanted})[0] == "needs_review"
    row["provenance"] = {"location": {"evidence_status": "observed"}}
    assert required_criterion_reason(row, {"required_location": wanted}) is None


def test_location_alias_does_not_override_city():
    row = {"location": "London, UK", "provenance": {"location": {"evidence_status": "observed"}}}
    assert required_criterion_reason(row, {"required_location": "Manchester, United Kingdom"})[0] == "needs_review"


@pytest.mark.parametrize("actual,wanted,expected", [
    ("Chief Financial Officer", "Head of Engineering", False),
    ("Director of Marketing", "Director of Sales", False),
    ("Former CTO", "CTO", False),
    ("Assistant to the CEO", "CEO", False),
    ("Vice President of Sales", "VP Sales", True),
    ("Chief Technology Officer", "CTO", True),
    ("Co-founder", "Founder", True),
    ("Senior Head of Engineering", "Head of Engineering", True),
])
def test_explicit_buyer_titles(actual, wanted, expected):
    assert is_decision_maker_title(actual, [wanted]) is expected


async def test_explicit_roles_override_generated_personas_and_filter_direct_results(monkeypatch):
    assert await llm.extract_target_outreach_roles("Decision Makers: CTO\nPersona: CEO") == ["CTO"]

    async def stored(*args, **kwargs):
        return [{"decision_makers": [{"name": "A", "title": "CFO"}, {"name": "B", "title": "CTO"}]}]

    monkeypatch.setattr(leads, "get_normalized_leads_for_request", stored)
    rows = await leads._get_request_companies("r", {"request_type": "direct_companies", "target_roles": ["CTO"]})
    assert [person["name"] for person in rows[0]["decision_makers"]] == ["B"]


@pytest.mark.parametrize("headline,snippet,expected", [
    ("Alex Doe - CTO at Another", "Started career at Acme", False),
    ("Alex Doe - CTO at Another", "CTO at Acme 2010–2015", False),
    ("Alex Doe - CTO at Another", "Former CTO at Acme", False),
    ("Alex Doe - CTO at Acme", "", True),
    ("Alex Doe - CTO | Acme", "", True),
])
async def test_current_employer_must_be_linked_to_title(monkeypatch, headline, snippet, expected):
    url = "https://www.linkedin.com/in/fixture"

    async def model(**kwargs):
        return {"decision_makers": [{"name": "Alex Doe", "title": "CTO", "linkedin_url": url}]}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    people = await llm.extract_decision_makers_from_serper(
        [{"title": headline, "snippet": snippet, "link": url}], "Acme"
    )
    assert bool(people) is expected


@pytest.mark.parametrize("activity,text,expected", [
    ("manufacturer", "We manufacture pumps for factories.", True),
    ("manufacturer", "We provide software to manufacturers.", False),
    ("manufacturer", "We are looking for a pump manufacturer.", False),
    ("manufacturer", "Our customer Acme manufactures pumps.", False),
    ("manufacturer", "We are not a pump manufacturer.", False),
    ("manufacturer", "We distribute pumps.", False),
    ("supplier", "We distribute pumps.", True),
    ("supplier", "Acme is a leading industrial pump supplier.", True),
    ("supplier", "Our suppliers manufacture valves.", False),
])
def test_activity_must_belong_to_the_business(activity, text, expected):
    assert bool(activity_evidence(activity, "Acme", text)) is expected


async def test_high_model_score_cannot_replace_factory_evidence(monkeypatch):
    async def model(**kwargs):
        assert "manufacturer" in kwargs["user_prompt"]
        return {"match_score": 99, "evidence": {}}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    dimensions = {"required_activity": "manufacturer"}
    source = {"url": "https://acme.test/products", "text": "Our partners manufacture pumps.",
              "structured": {"company_name": "Acme"}}
    page = {"url": "https://acme.test", "evidence_pages": [source]}
    row = await llm._extract_grounded_company(page, {"icp_dimensions": dimensions})
    assert required_criterion_reason(row, dimensions) == ("needs_review", "required_activity_unconfirmed")
    source["text"] = "We manufacture pumps."
    row = await llm._extract_grounded_company(page, {"icp_dimensions": dimensions})
    assert required_criterion_reason(row, dimensions) is None
    assert row["provenance"]["activity"]["source_url"] == source["url"]
    assert source["text"] in row["match_explanation"]


async def test_customer_mentioned_on_site_is_not_its_owner(monkeypatch):
    text = "Our customer Acme is hiring."

    async def model(**kwargs):
        return {"match_score": 99, "company_name": "Acme", "evidence": {"company_name": {"page": 0, "excerpt": text}}}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    page = {"url": "https://other.test", "evidence_pages": [{"url": "https://other.test/about", "text": text}]}
    row = await llm._extract_grounded_company(page, {})
    assert row["qualification_reason"] == "identity_unconfirmed"


def test_discovery_keeps_relevant_paths_within_two_page_limit():
    html = '<a href="/about">A</a><a href="/contact">C</a><a href="/manufacturing">M</a>'
    pages = scraper._discover_subpages(html, "https://acme.test", max_pages=2, evidence=True,
                                      preferred_url="https://acme.test/pumps?id=1#anchor")
    assert pages == ["https://acme.test/pumps", "https://acme.test/manufacturing"]
    assert not scraper._discover_subpages("empty", "https://acme.test", evidence=True,
                                         preferred_url="https://unrelated.test/products")


@pytest.mark.parametrize("raw,expected", [
    (" acme.test ", "https://acme.test"),
    ("//www.acme.test", "https://www.acme.test"),
    ("HTTP://www.acme.test:8080", "http://www.acme.test:8080"),
    ("https://acme.test", "https://acme.test"),
])
async def test_supplied_websites_respect_the_requested_scheme_and_host(monkeypatch, raw, expected):
    async def fetch(url, **options):
        assert url == expected
        return "", {"evidence_pages": [{"url": url, "structured": {"company_name": "Acme"}}]}

    monkeypatch.setattr(leads, "scrape_url_with_discovery", fetch)
    result = await leads._resolve_company(raw)
    assert result["website"] == result["source_url"] == expected
    assert result["qualification_status"] == "accepted"


def test_intake_urls_default_to_https_only_when_missing():
    from app.core.utils import normalize_urls_list

    assert normalize_urls_list("HTTP://www.acme.test/A?x=1,  https://acme.test\nhttpbin.test\n//acme.test") == [
        "http://www.acme.test/A?x=1", "https://acme.test", "https://httpbin.test", "https://acme.test",
    ]


async def test_supplied_companies_check_the_site_before_person_search(monkeypatch):
    async def search(query):
        return {"organic": [{"link": "https://directory.test/acme"}, {"link": "https://acme.test"}]}

    async def fetch(url, **options):
        assert options["homepage_only"] and options["evidence"]
        if url == "https://unknown.test":
            return "", {}
        name = "Acme Ltd" if url == "https://acme.test" else "Directory"
        return "", {"evidence_pages": [{"url": url, "structured": {"company_name": name}}]}

    monkeypatch.setattr(leads, "fetch_leads_from_serper", search)
    monkeypatch.setattr(leads, "scrape_url_with_discovery", fetch)
    supplied = await leads._resolve_company("Acme")
    assert supplied["website"] == "https://acme.test"
    assert supplied["qualification_status"] == "accepted"
    domain = await leads._resolve_company("acme.test")
    assert domain["company_name"] == "Acme Ltd"
    unknown = await leads._resolve_company("unknown.test")
    assert unknown["company_name"] == "unknown.test"
    assert unknown["qualification_status"] == "needs_review"


@pytest.mark.parametrize("mode,first_result,expected", [
    ("quick", "accepted", [["a", "b", "c"]]),
    ("standard", "empty", [["a", "b", "c"], ["d"]]),
    ("standard", "review", [["a", "b", "c"], ["d"]]),
    ("standard", "error", [["a", "b", "c"]]),
    ("deep", "accepted", [["a", "b", " A ", "c", "d"]]),
])
async def test_adaptive_company_search_stops_at_target_or_failure(db, monkeypatch, mode, first_result, expected):
    request = await TABLES["requests"].insert({"title": "Pilot", "user_id": "u", "status": "Pending"})
    calls = []

    async def generate(request_id, payload):
        assert not payload.get("_extra_queries_round")
        return ["a", "b", " A ", "c", "d"]

    async def fetch(queries):
        calls.append(queries)
        if len(calls) == 1:
            if first_result == "empty":
                return [], []
            if first_result == "error":
                return [], ["provider_rate_limited"]
        return [{"url": f"https://firm{len(calls)}.test"}], []

    async def classify(items):
        return items, [], []

    async def scrape(items, *args):
        row = {"website": items[0]["url"], "company_name": "Acme", "match_score": 80}
        if len(calls) == 1 and first_result == "review":
            row["qualification_reason"] = "identity_unconfirmed"
        return [row]

    async def no_enrichment(*args):
        return {}

    monkeypatch.setattr(leads, "_generate_and_store_queries", generate)
    monkeypatch.setattr(leads, "_fetch_all_serper_results", fetch)
    monkeypatch.setattr(leads, "process_serper_results_batch", classify)
    monkeypatch.setattr(leads, "_scrape_and_extract", scrape)
    monkeypatch.setattr(leads, "_enrich_qualified", no_enrichment)
    payload = {"user_id": "u", "num_leads": 1, "research_mode": mode}
    rows = await leads.run_lead_pipeline(request, payload)
    assert len(rows) == (0 if first_result == "error" else 1)
    if rows:
        await leads.run_lead_pipeline(request, payload)
    assert calls == expected
