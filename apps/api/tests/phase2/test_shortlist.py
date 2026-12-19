from datetime import datetime
from io import BytesIO

import openpyxl
import pytest
from pypdf import PdfReader

from app import suppression, usage
from app.db.models import TABLES
from app.pilot_metrics import summarize


async def test_decisions_persist_and_export_only_approved_ids(api, signup):
    h, uid = await signup()
    rid = await TABLES["requests"].insert({"user_id": uid, "status": "Completed", "title": "Trial", "created_at": datetime.utcnow()})
    ids = []
    for host in ("wanted", "other", "removed"):
        ids.append(await TABLES["leads"].insert({
            "request_id": rid, "user_id": uid, "title": "Same name", "url": f"https://{host}.example",
            "enrichment_status": "enriched", "qualification_status": "accepted", "match_score": 89.0,
        }))
    marks = {"valid_leads": [ids[0]], "invalid_leads": [ids[1]], "saved_companies": [ids[0]]}
    saved = await api.put(f"/api/requests/{rid}/lists", headers=h, json=marks)
    assert saved.status_code == 200, saved.text
    assert all(saved.json()[k] == v for k, v in marks.items())
    assert (await TABLES["requests"].get(_id=rid))["valid_leads"] == marks["valid_leads"]
    await suppression.add_suppression(uid, "removed.example", "", "manual")
    url = f"/api/leads/{rid}/export/companies"
    for fmt in ("csv", "xlsx", "pdf"):
        response = await api.post(url, headers=h, params={"format": fmt}, json={"lead_ids": [ids[0], ids[0], ids[2]]})
        assert response.status_code == 200, response.text[:300]
        assert response.headers["x-exported-count"] == "1"
        assert response.headers["x-omitted-count"] == "1"
        if fmt == "xlsx":
            book = openpyxl.load_workbook(BytesIO(response.content))
            data = str(list(book["Companies"].values))
        elif fmt == "pdf":
            data = "".join(p.extract_text() for p in PdfReader(BytesIO(response.content)).pages)
        else:
            data = response.content.decode("utf-8-sig")
        assert "wanted.example" in data and "accepted" in data
        assert "other.example" not in data and "removed.example" not in data
    assert (await api.post(url, headers=h, json={"lead_ids": []})).status_code == 422
    assert (await api.post(url, headers=h, json={"lead_ids": [ids[0], "outside"]})).status_code == 404
    other, _ = await signup("second@example.org")
    assert (await api.post(url, headers=other, json={"lead_ids": ids})).status_code == 404


async def test_rate_snapshots_and_unpriced_findings(db, monkeypatch):
    monkeypatch.setattr(usage, "MODEL_RATES", {"demo/fast": {"input": 1, "output": 2}})
    monkeypatch.setattr(usage, "FINDER_RATES", {"demo": {"hit": .04, "miss": 0}})
    async with usage.tracked("u", "r"):
        await usage.reserve("llm", provider="demo", model="fast")
        await usage.record_success("llm", provider="demo", model="fast", input_tokens=2000, output_tokens=500)
        await usage.reserve("llm", provider="demo", model="unknown")
        await usage.record_success("llm", provider="demo", model="unknown")
    await usage.record_finder("u", "demo", hit=True)
    await usage.record_finder("u", "other", hit=True)
    summary = await usage.get_summary("u")
    assert summary["priced_model_calls"] == 1 and summary["llm_calls"] == 2
    assert summary["finder_calls"] == 2 and summary["unpriced_finder_calls"] == 1
    assert summary["cost_usd"] == pytest.approx(.043 + usage.LLM_USD_PER_CALL)
    assert await usage.request_usage("other", "r") is None
    pipeline = await usage.request_usage("u", "r")
    assert pipeline["estimated_cost_usd"] == pytest.approx(.003 + usage.LLM_USD_PER_CALL)
    assert pipeline["model_calls"] == 2


def test_buyer_metrics_require_all_conditions_on_one_record():
    row = dict(run_id="r", company_id="a", contact_id="c", disposition="accepted", requirements_met="yes",
               company_correct="yes", has_first_party_evidence="yes", named_contact_found="yes",
               role_current="yes", target_role="yes", work_address="no", address_found="no", address_verified="no",
               review_minutes="1", allocated_provider_cost_usd="0.2")
    second = dict(row, company_id="b", company_correct="no", address_found="yes", address_verified="yes", work_address="yes")
    result = summarize([row, second])
    assert result["verified_address_yield"] == .5 and result["companies_with_verified_buyer"] == 0
    assert result["accepted_company_precision"] == result["target_buyer_precision"] == .5
    assert result["cost_per_verified_buyer_company_usd"] is None
    assert result["cost_per_buyer_company_usd"] == .4
    result = summarize([row, dict(second, company_id="a", contact_id="d", company_correct="yes")])
    assert result["companies_with_target_buyer"] == result["companies_with_verified_buyer"] == 1
    assert result["review_minutes_per_buyer_company"] == 2
    with pytest.raises(ValueError, match="Duplicate"):
        summarize([row, row])
