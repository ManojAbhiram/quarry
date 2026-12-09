"""Chromium against the built frontend, real API and SQLite, with synthetic provider results."""
import asyncio
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi.responses import FileResponse
from playwright.async_api import async_playwright, expect

pytestmark = pytest.mark.skipif(os.getenv("QUARRY_BROWSER_SMOKE") != "1", reason="opt-in browser smoke suite")
WEB = Path(__file__).resolve().parents[3] / "web"


@pytest.fixture
async def origin(tmp_path, monkeypatch):
    from app.api import teams
    from app.core.config import settings
    from app.db.models import TABLES
    from app.db.requests import update_request_status
    from app.main import app
    from app.p3 import wiring
    from app.services import leads

    dist = WEB / "dist"
    if not (dist / "index.html").is_file():
        pytest.fail("Build the web app before running the browser smoke tests.")
    nginx = (WEB / "nginx.conf").read_text(encoding="utf-8")
    csp = re.search(r'Content-Security-Policy "([^"]+)"', nginx)[1]

    async def static(path: str):
        file = (dist / path).resolve()
        if not file.is_relative_to(dist) or not file.is_file():
            file = dist / "index.html"
        return FileResponse(file, headers={"Content-Security-Policy": csp})

    async def direct_pipeline(request_id, companies, roles, user_id, search_key):
        lead_id = await TABLES["leads"].insert({
            "request_id": request_id, "user_id": user_id, "title": companies[0],
            "url": "https://acme.example/", "enrichment_status": "enriched",
        })
        for name, email in (("Visible Contact", "visible@acme.example"), ("Suppressed Contact", "hidden@acme.example")):
            await TABLES["decision_makers"].insert({"lead_id": lead_id, "name": name, "title": "CTO", "email": email})
        await update_request_status(request_id, "Completed", time_taken=1)

    monkeypatch.setattr(leads, "run_direct_companies_background", direct_pipeline)
    monkeypatch.setattr(teams, "smtp_configured", lambda: False)
    monkeypatch.setattr(wiring, "start_background", lambda: None)
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'browser.db').as_posix()}")
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setattr(settings, "FRONTEND_URL", base_url)
        app.add_api_route("/{path:path}", static, include_in_schema=False)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("The smoke-test API exited during startup.")
                    await asyncio.sleep(0.05)
            yield base_url
        finally:
            server.should_exit = True
            await task
            app.routes.pop()


async def signup(page, workspace, handle):
    await page.goto("/register")
    await expect(page.get_by_role("heading", name="Create your account")).to_be_visible()
    for name, value in (
        ("name", handle), ("email", f"{handle}@example.com"),
        ("org_name", workspace), ("org_domain", f"{handle}.example.com"),
        ("password", "test-passphrase-123"), ("confirm", "test-passphrase-123"),
    ):
        await page.locator(f'input[name="{name}"]').fill(value)
    await page.get_by_role("button", name="Create account").click()
    await page.get_by_role("button", name="Skip tour").click()
    await expect(page.get_by_role("dialog")).to_have_count(0)


async def post(page, path, data):
    cookies = await page.context.cookies()
    csrf = next(cookie["value"] for cookie in cookies if cookie["name"] == "quarry_csrf")
    response = await page.request.post(path, data=data, headers={"X-CSRF-Token": csrf})
    assert response.ok, f"{path} returned {response.status}: {await response.text()}"
    return await response.json()


async def test_two_accounts_share_a_browser_launched_request_and_list(origin):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        owner_ctx = await browser.new_context(base_url=origin, reduced_motion="reduce")
        member_ctx = await browser.new_context(
            base_url=origin, viewport={"width": 390, "height": 844}, reduced_motion="reduce",
        )
        for context in (owner_ctx, member_ctx):
            context.set_default_timeout(8_000)
            await context.route(re.compile(r"^https://"), lambda route: route.abort())
        owner, member = await owner_ctx.new_page(), await member_ctx.new_page()
        page_errors = []
        for page in (owner, member):
            page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            await signup(owner, "Shared team", "owner")
            await signup(member, "Member team", "member")

            await owner.goto("/profile#api-connections")
            await owner.get_by_label("Serper API key").fill("test-serper-key")
            await owner.get_by_role("button", name="Save key", exact=True).click()
            await expect(owner.get_by_text("Search key saved.")).to_be_visible()
            await owner.get_by_label("Provider", exact=True).select_option("openai")
            await owner.get_by_label("AI provider API key").fill("browser-test-key")
            await owner.get_by_role("button", name="Save connection").click()
            await owner.get_by_label("Primary model", exact=True).fill("test-model")
            await owner.get_by_role("button", name="Save models").click()
            await expect(owner.get_by_text("Model selected", exact=True)).to_be_visible()

            orgs = await (await owner.request.get("/api/orgs")).json()
            org_id = orgs["organizations"][0]["id"]
            draft = await post(owner, "/api/requests", {
                "name": "Browser research", "request_type": "direct_companies",
            })
            await owner.goto(f"/request/{draft['id']}/companies")
            company_field = owner.get_by_label("Company names or domains")
            await company_field.fill("Acme Browser")
            await company_field.press("Enter")
            await owner.get_by_role("button", name="Find decision makers").click()
            await expect(owner.get_by_role("heading", name="Request launched")).to_be_visible()
            await owner.goto(f"/request/{draft['id']}")
            company = owner.get_by_role("button", name="Acme Browser", exact=True)
            await company.press("Enter")
            drawer = owner.get_by_role("dialog", name="Acme Browser")
            await expect(drawer.get_by_role("button", name="Close", exact=True)).to_be_focused()
            await owner.keyboard.press("Escape")
            await expect(drawer).to_have_count(0)
            await expect(company).to_be_focused()
            await owner.get_by_role("button", name="Export", exact=True).click()
            async with owner.expect_download() as result:
                await owner.get_by_role("button", name="CSV (.csv)", exact=True).click()
            download = await result.value
            assert "Acme Browser" in (await download.path()).read_text(encoding="utf-8-sig")

            await post(owner, "/api/compliance/suppressions", {"value": "hidden@acme.example"})
            await owner.get_by_role("tab", name="Decision makers").click()
            async with owner.expect_download() as result:
                await owner.get_by_role("button", name="This company (CSV)").click()
            csv_path = await (await result.value).path()
            csv = csv_path.read_text(encoding="utf-8-sig")
            assert "visible@acme.example" in csv
            assert "hidden@acme.example" not in csv

            lead_list = await post(owner, "/api/lists", {"name": "Browser leads"})
            for kind, resource_id in (("request", draft["id"]), ("list", lead_list["_id"])):
                await post(owner, f"/api/orgs/{org_id}/shares", {
                    "resource_type": kind, "resource_id": resource_id,
                })
            invitation = await post(owner, f"/api/orgs/{org_id}/invites", {
                "email": "member@example.com", "role": "member",
            })
            invite = urlsplit(invitation["invite_url"])
            await member.goto(f"{invite.path}?{invite.query}")
            async with member.expect_response("**/api/orgs/invites/accept") as accepted:
                await member.get_by_role("button", name="Accept invitation").click()
            assert (await accepted.value).ok
            await member.wait_for_url("**/team")
            await expect(member.get_by_text("Manage Shared team: members, invites and shared work.")).to_be_visible()

            for route, title, detail in (
                ("/lead-requests", "Browser research", "Companies"),
                ("/lead-lists", "Browser leads", "This list has no leads yet."),
            ):
                await member.goto(route)
                shared = member.get_by_role("region", name="Shared with Shared team")
                await shared.get_by_role("button", name=f"Show details for {title}").press("Enter")
                await expect(shared.get_by_text(detail, exact=True)).to_be_visible()
                await expect(shared.get_by_role("button", name=re.compile("Stop sharing"))).to_have_count(0)
            assert page_errors == []
        finally:
            await browser.close()
