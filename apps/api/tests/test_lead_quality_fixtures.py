"""Synthetic, labelled cases for evidence, qualification, and provider failure."""

import json
from datetime import date, datetime, timezone
from pathlib import Path
from time import monotonic

import httpx
import pytest

from app.core.discovery_quality import is_non_company_page, required_criterion_reason
from app.core.utils import canonical_host
from app.db.models import TABLES
from app.outreach.service import contact_review_reason
from app.search_trial import GROUPS, _search, trial_intents
from app.services import llm, serper
from app.services.ai_providers import ProviderError
from app.services.llm import discovery_failure_code
from app.verification.types import VerificationResult
from app.waterfall import service as waterfall


@pytest.mark.parametrize(("url", "non_company"), [
    pytest.param("https://pumpworks.example/about", False, id="official-company"),
    pytest.param("https://pumpworks.example/locations/pune", False, id="official-branch"),
    pytest.param("https://papers.example/journal/pumpworks", True, id="publication-about-company"),
])
def test_source_type_matches_the_reviewed_label(url, non_company):
    assert is_non_company_page(url) is non_company


@pytest.mark.parametrize(("field", "actual", "evidence_status", "required", "expected"), [
    pytest.param("location", "Pune, India", "observed", "India", None, id="confirmed-required-location"),
    pytest.param("location", "United States", "observed", "India",
                 ("excluded", "required_location_mismatch"), id="confirmed-out-of-region"),
    pytest.param("location", "Pune, India", "inferred", "India",
                 ("needs_review", "required_location_unconfirmed"), id="unverified-region"),
    pytest.param("industry", "Industrial Pumps", "observed", "Industrial Pumps", None, id="confirmed-industry"),
])
def test_hard_criterion_matches_the_reviewed_label(field, actual, evidence_status, required, expected):
    record = {field: actual, "provenance": {field: {"evidence_status": evidence_status}}}
    assert required_criterion_reason(record, {f"required_{field}": required}) == expected


def test_provider_error_fixture_is_not_a_successful_empty_result():
    assert discovery_failure_code(ProviderError("rate_limited")) == "provider_rate_limited"


async def test_labelled_first_party_and_current_role_baseline(db, monkeypatch):
    fixture = json.loads((Path(__file__).parent / "fixtures/lead_quality_places.json").read_text(encoding="utf-8"))
    hq, branch, duplicate, unrelated = fixture["places"]
    official = hq["website"]
    for place in fixture["places"]:
        assert canonical_host(place["website"]) == place["expected_domain"]
    assert {canonical_host(place["website"]) for place in (hq, branch, duplicate)} == {hq["expected_domain"]}
    text = "Pumpworks builds industrial pumps. The main office is located in India."
    model_calls = 0
    search_calls = {"discovery": 0, "people": 0}
    current_url = "https://www.linkedin.com/in/fixture-current/"
    former_url = "https://www.linkedin.com/in/fixture-former/"

    def search_response(request):
        purpose = json.loads(request.content)["q"]
        search_calls[purpose] += 1
        results = [{"link": place["website"], "title": place["brand"]} for place in fixture["places"]]
        if purpose == "people":
            results = [
                {"link": current_url, "title": "Fixture Current - CTO at Pumpworks"},
                {"link": former_url, "title": "Fixture Former - Chief Executive of Different Fixture",
                 "snippet": "Former CTO at Pumpworks."},
            ]
        return httpx.Response(200, json={"organic": results})

    async def model(**kwargs):
        nonlocal model_calls
        model_calls += 1
        if kwargs.get("purpose") == "company_qualification":
            return {
                "company_name": "Pumpworks", "match_score": 85, "location": "India", "buyer_fit": "buyer",
                "employee_size_estimate": "150",
                "evidence": {
                    "company_name": {"page": 0, "excerpt": text},
                    "buyer_fit": {"page": 0, "excerpt": "Pumpworks builds industrial pumps."},
                    "location": {"page": 0, "excerpt": text},
                    "employee_size_estimate": {"page": 0, "excerpt": text},
                },
            }
        return {"decision_makers": [
            {"name": name, "title": "CTO", "linkedin_url": url}
            for name, url in (("Fixture Current", current_url), ("Fixture Former", former_url))
        ]}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    started = monotonic()
    async with httpx.AsyncClient(transport=httpx.MockTransport(search_response)) as client:
        raw = await serper._search(client, "fixture-key", {"q": "discovery"}, retry=False)
        assert len(raw["organic"]) == len(fixture["places"])
        source = {"url": branch["official_evidence"], "text": text, "structured": {}}
        rows = await llm.extract_leads_from_pages([
            {"url": official, "title": "Pumpworks", "evidence_pages": [source]},
            {"url": unrelated["website"], "title": "Pumpworks", "evidence_pages": [source]},
        ], {})
        accepted = [row for row in rows if not row.get("qualification_reason") and not required_criterion_reason(
            row, {"required_location": fixture["required_country"]},
        )]
        assert [row["website"] for row in accepted] == [official]
        assert accepted[0]["provenance"]["company_name"]["source_url"] == branch["official_evidence"]
        assert not accepted[0].get("employee_size_estimate")
        assert rows[1]["qualification_reason"] == unrelated["disposition"]

        owner = await TABLES["users"].insert({"email": "fixture-owner@example.org"})
        lead_id = await TABLES["leads"].insert({
            "user_id": owner, "url": official, "title": "Pumpworks", "provenance": accepted[0]["provenance"],
        })
        first_accepted_ms = round((monotonic() - started) * 1000, 2)
        people = await serper._search(client, "fixture-key", {"q": "people"}, retry=False)
        contacts = await llm.extract_decision_makers_from_serper(people["organic"], "Pumpworks")
    assert [contact["name"] for contact in contacts] == ["Fixture Current"]
    contact_id = await TABLES["decision_makers"].insert({"lead_id": lead_id, **contacts[0]})

    address = "current@pumpworks.example"

    async def finder(*args, **kwargs):
        return {"found": True, "email": address, "email_type": "work", "provider": "hunter",
                "email_source_url": branch["official_evidence"], "confidence": 95, "tried": []}

    async def verifier(email, _config):
        return VerificationResult(email, "verified", "fixture_mailbox_confirmed", "provider:fixture", catch_all=False)

    monkeypatch.setattr(waterfall, "run_waterfall", finder)
    monkeypatch.setattr(waterfall, "verify", verifier)
    await waterfall.enrich_lead(owner, lead_id, contact_id)
    saved = await TABLES["decision_makers"].get(_id=contact_id)
    assert saved["email"] == address and saved["email_source"] == "hunter"
    assert contact_review_reason(saved, datetime.now(timezone.utc).replace(tzinfo=None)) is None
    assert model_calls == 2
    assert search_calls == {"discovery": 1, "people": 1}
    print(json.dumps({
        "accepted_unique_companies": len(accepted), "company_domain_precision": 1.0,
        "first_party_identity_evidence_coverage": 1.0, "current_role_precision": 1.0,
        "decision_maker_calls_per_accepted_company": search_calls["people"] / len(accepted),
        "search_calls": sum(search_calls.values()), "model_calls": model_calls,
        "time_to_first_saved_accepted_row_ms": first_accepted_ms, "total_duration_ms": round((monotonic() - started) * 1000, 2),
        "found_addresses": 1, "eligible_verified_addresses": 1,
    }))


def test_provider_trial_uses_equal_queries_and_stores_links_without_query_strings():
    root = Path(__file__).resolve().parents[3]
    plan = root / "docs/superpowers/plans/2026-12-10-quarry-lead-quality.md"
    intents = trial_intents(plan, date(2026, 12, 10))
    assert len({intent.case_id for intent in intents}) == 48
    assert all(sum(intent.group == group for intent in intents) == 12 for group in GROUPS)
    intent = next(intent for intent in intents if intent.group == "signals")
    calls = []

    def transport(request):
        payload = json.loads(request.content)
        calls.append(payload)
        url = "https://pumpworks.example/about?tracking=private#source"
        return httpx.Response(200, json={"organic": [{"link": url}], "results": [{"url": url}]})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        for provider in ("serper", "exa"):
            status, urls = _search(client, provider, "fixture-key", intent)
            assert status["outcome"] == "ok" and urls == ["https://pumpworks.example/about"]
    assert calls[0]["q"] == calls[1]["query"] == intent.query
    assert calls[0]["gl"] == calls[1]["userLocation"].lower()
    assert calls[0]["num"] == calls[1]["numResults"] == 10
