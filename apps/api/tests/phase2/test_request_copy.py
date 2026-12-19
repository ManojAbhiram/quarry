"""Copy an existing research setup into a fresh, owner-only draft."""

from unittest.mock import AsyncMock

from app.core.security_crypto import encrypt_secret
from app.db.models import TABLES
from app.schemas.request_intake import RequestIntakeCreate
from app.services import leads, request_intake_service


async def test_copy_direct_keeps_inputs_separate_from_review_and_requires_owner(api, signup, monkeypatch):
    headers, owner = await signup()
    other, _ = await signup("second@example.org")
    source = await TABLES["requests"].insert({
        "title": "Shortlist", "status": "Completed", "user_id": owner, "request_type": "direct_companies",
        "input_companies": ["Example", "company.test"], "target_roles": ["Head of Purchasing"],
        "research_mode": "deep", "queries": ["old"], "valid_leads": ["accepted"], "manual_adds": [{"name": "Old"}],
        "result_summary": {"accepted": 2, "requested": 2},
    })
    path = f"/api/requests/{source}/draft"
    assert (await api.post(path, headers=other)).status_code == 404
    response = await api.post(path, headers=headers)
    assert response.status_code == 201, response.text
    draft_id = response.json()["id"]
    assert draft_id != source
    assert not await TABLES["jobs"].find()
    assert not await TABLES["usage_events"].find()
    docs = {doc["id"]: doc for doc in (await api.get("/api/requests", headers=headers)).json()}
    draft = docs[draft_id]
    assert draft["status"] == "Draft" and docs[source]["status"] == "Completed"
    assert draft["research_mode"] == "deep" and draft["request_type"] == "direct_companies"
    assert draft["target_roles"] == ["Head of Purchasing"] and draft["input_companies"] == ["Example", "company.test"]
    assert draft["valid_leads"] == draft["manual_adds"] == [] and draft["result_summary"] is None
    await TABLES["users"].update(owner, {"serper_api_key_encrypted": encrypt_secret("fixture-key")})
    monkeypatch.setattr("app.api.request_intake.require_connection", lambda: None)
    launched = await api.post(f"/api/requests/launch-direct?draft_id={draft_id}", headers=headers, json={
        "companies": draft["input_companies"], "target_roles": draft["target_roles"], "research_mode": "standard",
    })
    assert launched.status_code == 202 and launched.json()["request_id"] == draft_id
    assert (await TABLES["requests"].get(_id=source))["research_mode"] == "deep"


async def test_copy_icp_keeps_criteria_roles_and_original_quantity(api, signup):
    headers, owner = await signup()
    source = await TABLES["requests"].insert({
        "title": "Industrial", "status": "Failed", "user_id": owner, "request_type": "icp",
        "research_mode": "quick", "result_summary": {"requested": 26}, "failure_reason": "Out of credits",
    })
    await TABLES["product_intake"].insert({"request_id": source, "product_name": "Pumps", "product_description": "Water"})
    await TABLES["icp_profiles"].insert({
        "request_id": source, "required_activity": "manufacturer", "required_location": "IN",
        "target_roles": ["Head of Research and Development"], "team_structure": {"value": "Purchasing"},
        "queries": ["old"],
    })
    cloned = await api.post(f"/api/requests/{source}/draft", headers=headers)
    draft_id = cloned.json()["id"]
    late = await api.put(f"/api/requests/{source}", headers=headers, json={
        "research_mode": "standard", "icp_dimensions": {"target_roles": ["CFO"]},
    })
    assert late.status_code == 409
    edited = await api.put(f"/api/requests/{draft_id}", headers=headers, json={"research_mode": "standard"})
    draft = edited.json()
    assert draft["status"] == "Draft" and draft["research_mode"] == "standard"
    assert draft["failure_reason"] is None and draft["result_summary"] is None
    assert draft["product_intake"] == {"product_name": "Pumps", "product_description": "Water", "num_leads": 26}
    assert draft["icp_dimensions"]["target_roles"] == ["Head of Research and Development"]
    assert draft["icp_dimensions"]["required_activity"] == "manufacturer"
    assert draft["icp_dimensions"]["required_location"] == "IN"
    assert draft["icp_dimensions"]["team_structure"] == {"value": "Purchasing"}
    assert "queries" not in (await TABLES["icp_profiles"].get(request_id=draft_id))
    assert (await TABLES["icp_profiles"].get(request_id=source))["target_roles"] == ["Head of Research and Development"]
    assert not await TABLES["jobs"].find()
    assert not await TABLES["usage_events"].find()


async def test_explicit_compound_role_is_one_title_in_research_results_and_exports(api, signup, monkeypatch):
    headers, owner = await signup()
    role = "Head of Research and Development"
    body = RequestIntakeCreate(
        product_intake={
            "product_name": "Pumps", "product_category": "Parts", "one_liner": "Components",
            "deployment_model": "", "primary_value_prop": "", "pricing_model": "", "existing_competitors": "",
            "deal_size_acv": "", "target_geographies": "US", "product_description": "Parts",
        },
        icp_dimensions={
            "firmographic": "", "technographic": "", "team_structure": "Persona: CEO",
            "buying_signals": "", "compliance": "", "deployment_pref": "", "target_roles": [role],
        },
        num_leads=14,
    )
    rid = await request_intake_service.create_request(body, owner)
    doc = await TABLES["requests"].get(_id=rid)
    assert doc["target_roles"] == [role]
    assert (await TABLES["product_intake"].get(request_id=rid))["num_leads"] == 14
    search = AsyncMock(return_value={"organic": []})
    people = [{"name": "Toni One", "title": role}, {"name": "Toni Two", "title": "Business Development Manager"}]
    monkeypatch.setattr(leads, "fetch_leads_from_serper", search)
    monkeypatch.setattr(leads, "extract_decision_makers_from_serper", AsyncMock(return_value=people))
    result = await leads._enrich_leads_with_decision_makers(
        [{"company_name": "Example"}], {**body.model_dump(), "ideal_lead_profile": doc["ideal_lead_profile"]}, rid,
    )
    assert f'"{role}"' in search.await_args.args[0]
    assert result[0]["decision_makers"] == people[:1]
    lid = await TABLES["leads"].insert({
        "user_id": owner, "request_id": rid, "url": "https://company.test", "title": "Example",
        "qualification_status": "accepted", "enrichment_status": "enriched",
    })
    for person in people:
        await TABLES["decision_makers"].insert({**person, "lead_id": lid})
    export = await api.get(f"/api/leads/{rid}/export/decision-makers", headers=headers)
    assert export.status_code == 200 and "Toni One" in export.text and "Toni Two" not in export.text
