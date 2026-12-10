"""Synthetic, labelled cases for evidence, qualification, and provider failure."""

import json

import pytest

from app.core.discovery_quality import is_non_company_page, required_criterion_reason
from app.services.ai_providers import ProviderError
from app.services import llm
from app.services.llm import discovery_failure_code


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


async def test_labelled_first_party_and_current_role_baseline(monkeypatch):
    official = "https://pumpworks.example"
    branch = f"{official}/locations/pune"
    unrelated = "https://another-pumpworks.example"
    text = "Pumpworks builds industrial pumps."
    model_calls = 0

    async def model(**kwargs):
        nonlocal model_calls
        model_calls += 1
        if kwargs.get("purpose") == "company_qualification":
            return {
                "company_name": "Pumpworks", "match_score": 85,
                "employee_size_estimate": "150",
                "evidence": {
                    "company_name": {"page": 0, "excerpt": text},
                    "employee_size_estimate": {"page": 0, "excerpt": text},
                },
            }
        return {"decision_makers": [
            {"name": name, "title": "CTO", "linkedin_url": url}
            for name, url in (("Fixture Current", current_url), ("Fixture Former", former_url))
        ]}

    monkeypatch.setattr(llm, "_llm_json_completion", model)
    source = {"url": branch, "text": text, "structured": {}}
    rows = await llm.extract_leads_from_pages([
        {"url": official, "title": "Pumpworks", "evidence_pages": [source]},
        {"url": unrelated, "title": "Pumpworks", "evidence_pages": [source]},
    ], {})
    accepted = [row for row in rows if not row.get("qualification_reason")]
    assert [row["website"] for row in accepted] == [official]
    assert accepted[0]["provenance"]["company_name"]["source_url"] == branch
    assert not accepted[0].get("employee_size_estimate")
    assert rows[1]["qualification_reason"] == "identity_unconfirmed"

    current_url = "https://www.linkedin.com/in/fixture-current/"
    former_url = "https://www.linkedin.com/in/fixture-former/"
    contacts = await llm.extract_decision_makers_from_serper([
        {"link": current_url, "title": "Fixture Current - CTO at Pumpworks"},
        {"link": former_url, "title": "Fixture Former - Chief Executive of Different Fixture",
         "snippet": "Former CTO at Pumpworks."},
    ], "Pumpworks")
    assert [contact["name"] for contact in contacts] == ["Fixture Current"]
    assert model_calls == 2
    print(json.dumps({
        "companies_accepted": len(accepted), "correct_company_identities": 1,
        "companies_with_first_party_identity_evidence": 1,
        "contacts_accepted": len(contacts), "correct_current_roles": 1, "model_calls": model_calls,
    }))
