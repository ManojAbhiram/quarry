"""The second finder on unusable addresses requires explicit consent."""

import pytest

from app.db.models import TABLES
from app.suppression import add_suppression
from app.verification.types import VerificationResult
from app.waterfall import service
from app.waterfall.providers import Found, Person


async def test_finder_usage_records_only_successful_keyed_responses(monkeypatch):
    events = []

    async def record(owner, name, *, hit):
        events.append((owner, name, hit))

    async def key(*args, **kwargs):
        return "test-key"

    async def miss(*args):
        return None

    async def error(*args):
        raise RuntimeError("provider offline")

    async def hit(*args):
        return Found("dee@acme.test", 0.9, "work")

    monkeypatch.setattr(service.usage, "record_finder", record)
    monkeypatch.setattr(service, "_resolve_key", key)
    monkeypatch.setattr(service.REGISTRY["hunter"], "find_email", miss)
    monkeypatch.setattr(service.REGISTRY["snov"], "find_email", error)
    monkeypatch.setattr(service.REGISTRY["pdl"], "find_email", hit)
    await service.run_waterfall("owner", Person(name="Dee Fox", domain="acme.test"))
    assert events == [("owner", "hunter", False), ("owner", "pdl", True)]


@pytest.mark.parametrize("opt_in,suppressed,expected", [
    (False, False, ["hunter"]), (True, True, ["hunter"]), (True, False, ["hunter", "pdl"]),
])
async def test_selected_finder_fallback_is_bounded(api, signup, monkeypatch, opt_in, suppressed, expected):
    headers, owner = await signup()
    lead = await TABLES["leads"].insert({"request_id": "r", "user_id": owner, "url": "https://acme.test"})
    contact = await TABLES["decision_makers"].insert({"lead_id": lead, "name": "Dee Fox"})
    calls = []
    if suppressed:
        await add_suppression(owner, "info@acme.test")

    async def finder(uid, person, order, owner_key_only):
        assert owner_key_only
        provider = order[0]
        calls.append(provider)
        address = "info@acme.test" if provider == "hunter" else "dee@acme.test"
        return {"found": True, "email": address, "email_type": "work", "provider": provider, "confidence": 0.9,
                "email_source_url": None, "tried": [{"provider": provider, "status": "hit"}]}

    async def verify(email, config):
        return VerificationResult(email, "verified", "fixture", "provider:fixture", catch_all=False)

    monkeypatch.setattr(service, "run_waterfall", finder)
    monkeypatch.setattr(service, "verify", verify)
    url = f"/api/enrichment/leads/{lead}/waterfall"
    assert (await api.post(url, headers=headers, json={"allow_fallback": True})).status_code == 422
    response = await api.post(url, headers=headers, json={"decision_maker_id": contact, "allow_fallback": opt_in})
    assert response.status_code == 200
    assert calls == expected
    assert "info@acme.test" not in response.text
    saved = await TABLES["decision_makers"].get(_id=contact)
    if len(expected) == 2:
        assert saved["email"] == "dee@acme.test"
        assert [item["provider"] for item in response.json()["results"][0]["tried"]] == expected
    else:
        assert not saved.get("email")
