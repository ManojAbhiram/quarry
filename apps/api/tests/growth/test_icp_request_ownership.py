from app.db.models import TABLES
import json

import httpx
import pytest

from app.services import llm, request_intake_service, scraper
from app.services.ai_providers import ProviderError


PAYLOAD = {
    "product_name": "Solar scheduling",
    "product_category": "Scheduling",
    "one_liner": "Scheduling for installers",
    "deployment_model": "SaaS",
    "primary_value_prop": "Coordinate installation crews",
    "pricing_model": "Seat",
    "existing_competitors": "",
    "deal_size_acv": "",
    "target_geographies": "US",
    "product_description": "A scheduling application",
}


async def test_generate_icp_only_accesses_an_owned_request(api, signup, monkeypatch):
    owner, _ = await signup("icp-owner@example.com")
    other, _ = await signup("icp-other@example.com")
    draft = await api.post("/api/requests", headers=owner, json={"name": "Owned draft"})
    assert draft.status_code == 201
    request_id = draft.json()["id"]

    async def generate(_payload):
        return {
            "firmographic": "Solar installers", "technographic": "Scheduling software",
            "team_structure": "Installation managers", "buying_signals": "New operations team",
            "compliance": "None specified", "deployment_pref": "Cloud",
        }

    monkeypatch.setattr(request_intake_service, "generate_structured_icp", generate)
    path = "/api/requests/generate-icp"
    for candidate in (request_id, "missing"):
        response = await api.post(path, params={"request_id": candidate}, headers=other, json=PAYLOAD)
        assert response.status_code == 404
        assert not await TABLES["icp_profiles"].get(request_id=candidate)

    own_response = await api.post(path, params={"request_id": request_id}, headers=owner, json=PAYLOAD)
    assert own_response.status_code == 200
    assert (await TABLES["icp_profiles"].get(request_id=request_id))["firmographic"]["value"] == "Solar installers"


@pytest.mark.parametrize("source", ["description", "website", "document"])
async def test_source_analysis_returns_product_description(api, signup, monkeypatch, source):
    headers, _ = await signup("intake@example.com")
    content = "Dispatch software for commercial solar installers."

    async def scrape(_url, *, homepage_first):
        assert homepage_first
        return content, {}

    async def complete(_model, _system, prompt, *_args):
        assert content in prompt
        example = json.loads(prompt.split("with these exact keys:", 1)[1])
        assert "product_description" in example
        return json.dumps({"product_description": content})

    monkeypatch.setattr(request_intake_service, "scrape_url_with_discovery", scrape)
    monkeypatch.setattr(llm, "complete", complete)
    inputs = {
        "description": {"data": {"description": content}},
        "website": {"data": {"urls": "https://example.com"}},
        "document": {"files": {"files": ("product.txt", content, "text/plain")}},
    }
    response = await api.post("/api/requests/analyze-source", headers=headers, **inputs[source])
    assert response.status_code == 200, response.text
    assert response.json()["product_description"] == content


@pytest.mark.parametrize("homepage", [
    "<main><p>{content}</p><a href='/about'>About</a><a href='/contact'>Contact</a></main>",
    "<main><div>{content}</div></main>",
])
async def test_website_analysis_includes_homepage_text(api, signup, monkeypatch, homepage):
    headers, _ = await signup("website-intake@example.com")
    content = "Dispatch software for commercial solar installers."
    secondary_page = "<p>General information about our company. </p>" * 100

    def fetch(request):
        html = homepage.format(content=content) if request.url.path == "/" else secondary_page
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(fetch), **kwargs)

    async def complete(_model, _system, prompt, *_args):
        assert content in prompt
        return json.dumps({"product_description": content})

    monkeypatch.setattr(scraper, "GuardedAsyncClient", client)
    monkeypatch.setattr(scraper, "ENABLE_PLAYWRIGHT", False)
    monkeypatch.setattr(llm, "complete", complete)
    response = await api.post("/api/requests/analyze-source", headers=headers, data={"urls": "https://example.com"})
    assert response.status_code == 200, response.text
    assert response.json()["product_description"] == content


async def test_intake_reports_provider_failure_without_saving_a_generic_icp(api, signup, monkeypatch):
    headers, _ = await signup("intake-provider@example.com")
    draft = await api.post("/api/requests", headers=headers, json={"name": "Draft"})
    request_id = draft.json()["id"]

    async def complete(*_args):
        raise ProviderError("rejected_credentials")

    monkeypatch.setattr(llm, "complete", complete)
    response = await api.post("/api/requests/analyze-source", headers=headers, data={"description": "Solar dispatch"})
    assert response.status_code == 502
    assert "rejected these credentials" in response.json()["detail"]

    response = await api.post(
        "/api/requests/generate-icp", params={"request_id": request_id}, headers=headers, json=PAYLOAD,
    )
    assert response.status_code == 502
    assert "rejected these credentials" in response.json()["detail"]
    assert not await TABLES["icp_profiles"].get(request_id=request_id)
