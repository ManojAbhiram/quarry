"""Chromium against the built frontend, real API and SQLite, with synthetic provider results."""
import asyncio
import gzip
import json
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
    from app.api import request_intake, teams
    from app.core.config import settings
    from app.db.models import TABLES
    from app.db.requests import update_request_status
    from app.main import app
    from app.p3 import wiring
    from app.services import leads, request_intake_service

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

    async def direct_pipeline(request_id, companies, roles, user_id, search_key, research_mode='standard'):
        lead_id = await TABLES["leads"].insert({
            "request_id": request_id, "user_id": user_id, "title": companies[0],
            "url": "https://acme.example/", "enrichment_status": "enriched",
        })
        for name, email in (("Visible Contact", "visible@acme.example"), ("Suppressed Contact", "hidden@acme.example")):
            await TABLES["decision_makers"].insert({"lead_id": lead_id, "name": name, "title": "CTO", "email": email})
        await update_request_status(request_id, "Completed", time_taken=1)

    monkeypatch.setattr(leads, "run_direct_companies_background", direct_pipeline)
    async def generate_icp(_intake):
        return {key: "Fixture criterion" for key in (
            "firmographic", "technographic", "team_structure", "buying_signals", "compliance", "deployment_pref",
        )}

    async def discovery(request_id, payload, _description, user_id, _key):
        criteria = payload["icp_dimensions"]
        assert criteria["required_location"] == "India"
        lead_id = await TABLES["leads"].insert({
            "request_id": request_id, "user_id": user_id, "title": "Evidence Fixture",
            "url": "https://evidence.example/", "enrichment_status": "enriched",
            "qualification_status": "accepted", "match_score": 80,
            "provenance": {"company_name": {
                "source_url": "evidence.example/about",
                "evidence_text": "Evidence Fixture provides commercial scheduling.",
                "evidence_status": "observed", "method": "page_scrape",
            }},
        })
        for name, email in (
            ("Reviewed ICP Contact", "visible@evidence.example"),
            ("Suppressed ICP Contact", "hidden@evidence.example"),
        ):
            await TABLES["decision_makers"].insert({
                "lead_id": lead_id, "name": name, "title": "CTO", "email": email, "email_type": "work",
            })
        await update_request_status(request_id, "Completed", time_taken=1, result_summary={
            "outcome": "partial", "requested": payload["num_leads"], "accepted": 1,
            "needs_review": 0, "excluded": 0, "reason_codes": [],
        })

    async def standard_discovery(request_id, payload, user_id, key):
        assert payload["research_mode"] == "standard"
        return await discovery(request_id, payload, "", user_id, key)

    monkeypatch.setattr(leads, "run_pipeline_background", standard_discovery)
    monkeypatch.setattr(request_intake_service, "generate_structured_icp", generate_icp)
    monkeypatch.setattr(request_intake, "run_parallel_pipelines", discovery)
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


async def signup(page, workspace, handle, website=None):
    await page.goto("/register")
    await expect(page.get_by_role("heading", name="Create your account")).to_be_visible()
    for name, value in (
        ("name", handle), ("email", f"{handle}@example.com"),
        ("org_name", workspace), ("org_domain", website if website is not None else f"{handle}.example.com"),
        ("password", "test-passphrase-123"), ("confirm", "test-passphrase-123"),
    ):
        await page.locator(f'input[name="{name}"]').fill(value)
    await page.get_by_role("button", name="Create account").click()
    await page.get_by_role("button", name="Skip tour").click()
    await expect(page.get_by_role("dialog")).to_have_count(0)


async def test_open_workspace_returns_to_login_at_session_timeout(origin):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(base_url=origin, reduced_motion="reduce")
        await page.clock.install()
        await signup(page, "Session fixture", "timed")
        await expect(page).to_have_url(re.compile(r"/lead-requests$"))
        await page.clock.fast_forward(600_000)
        await expect(page).to_have_url(re.compile(r"/login$"))
        assert await page.evaluate("localStorage.getItem('session')") is None
        await browser.close()


async def test_pilot_signup_website_is_optional_and_privacy_contact_is_public(origin, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "PRIVACY_CONTACT_EMAIL", "privacy@example.org")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        public = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
        await public.goto("/privacy")
        await expect(public.get_by_role("link", name="Contact Quarry about a privacy request")).to_have_attribute(
            "href", "mailto:privacy@example.org",
        )
        await signup(public, "North Fixture", "pilot-north", website="")
        await expect(public).to_have_url(re.compile(r"/lead-requests$"))
        for handle in ("pilot-east", "pilot-west"):
            page = await browser.new_page(base_url=origin)
            await signup(page, handle, handle, website="shared.example.org")
            await expect(page).to_have_url(re.compile(r"/lead-requests$"))
            await page.close()
        await browser.close()


async def assert_signup_grid(page, columns):
    names = ("name", "email", "org_name", "org_domain", "password", "confirm")
    boxes = [await page.locator(f'input[name="{name}"]').bounding_box() for name in names]
    assert all(boxes)
    assert await page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    for i, box in enumerate(boxes):
        assert box["width"] == pytest.approx(boxes[0]["width"], abs=1)
        assert box["x"] == pytest.approx(boxes[i % columns]["x"], abs=1)
        if i % columns:
            assert box["y"] == pytest.approx(boxes[i - 1]["y"], abs=1)
            assert box["x"] > boxes[i - 1]["x"] + boxes[i - 1]["width"]
        elif i:
            assert box["y"] > boxes[i - 1]["y"] + boxes[i - 1]["height"]


async def test_public_product_and_suggestion(origin, monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.config import settings
    from app.services import email

    deliver = AsyncMock()
    monkeypatch.setattr(email, "_deliver", deliver)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "sender@example.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "mock-smtp-password")
    monkeypatch.setattr(settings, "SUGGESTIONS_ADMIN_EMAIL", "admin@example.com")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
        await page.goto("/")
        await expect(page.get_by_role("heading", level=1)).to_contain_text("Find the right companies")
        assert await page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        appearance = page.get_by_role("button", name="Appearance")
        await appearance.click()
        await expect(page.get_by_role("menuitemradio", name="System", exact=False)).to_have_attribute("aria-checked", "true")
        await page.emulate_media(color_scheme="dark")
        await expect(page.locator("html")).to_have_class("dark")
        await page.get_by_role("menuitemradio", name="Light", exact=True).click()
        await expect(page.locator("html")).to_have_class("light")
        await page.get_by_role("button", name="Colour palette").click()
        await page.get_by_role("menuitemradio", name="Midnight", exact=False).click()
        await expect(page.locator("html")).to_have_attribute("data-palette", "midnight")
        await page.get_by_role("tab", name="Research my list").click()
        await expect(page.get_by_role("heading", name="Start with companies you know")).to_be_visible()
        await page.get_by_role("textbox", name="Name", exact=True).fill("Riley")
        await page.get_by_role("textbox", name="Email", exact=True).fill("visitor@example.com")
        await page.get_by_role("textbox", name="Suggestion", exact=True).fill("Add a team size filter.")
        await page.get_by_role("button", name="Send suggestion").click()
        await expect(page.get_by_role("status")).to_contain_text("Suggestion sent")
        assert deliver.await_args.args[0]["To"] == "admin@example.com"
        await page.get_by_role("link", name="Get started").click()
        await expect(page.get_by_role("heading", name="Create your account")).to_be_visible()
        await appearance.click()
        await expect(page.get_by_role("menuitemradio", name="Light", exact=True)).to_have_attribute("aria-checked", "true")
        await page.get_by_role("menuitemradio", name="System", exact=False).click()
        await expect(page.locator("html")).to_have_class("dark")
        await assert_signup_grid(page, columns=1)
        await page.set_viewport_size({"width": 1280, "height": 900})
        await assert_signup_grid(page, columns=2)
        await page.get_by_role("button", name="Create account").click()
        await expect(page.locator('input[name="org_name"]')).to_have_attribute("aria-invalid", "true")
        await assert_signup_grid(page, columns=2)
        await browser.close()


async def post(page, path, data):
    cookies = await page.context.cookies()
    csrf = next(cookie["value"] for cookie in cookies if cookie["name"] == "quarry_csrf")
    response = await page.request.post(path, data=data, headers={"X-CSRF-Token": csrf})
    assert response.ok, f"{path} returned {response.status}: {await response.text()}"
    return await response.json()


async def record_startup(page, request_path):
    """Measure each route with an empty cache and the same mobile device profile."""
    session = await page.context.new_cdp_session(page)
    await session.send("Network.enable")
    await session.send("Network.setCacheDisabled", {"cacheDisabled": True})
    await session.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": 100,
        "downloadThroughput": 200_000, "uploadThroughput": 93_750,
    })
    await session.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.add_init_script("""
        window.lastContentPaint = null;
        new PerformanceObserver(list => {
            window.lastContentPaint = list.getEntries().at(-1).startTime;
        }).observe({type: 'largest-contentful-paint', buffered: true});
    """)
    routes = (
        ("/dashboard", page.get_by_role("heading", name="Dashboard", exact=True)),
        (request_path, page.get_by_text("1 of 10 companies qualified", exact=True)),
    )
    for path, ready in routes:
        await page.goto(path)
        await expect(ready).to_be_visible(timeout=20_000)
        metrics = await page.evaluate("""async () => {
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const nav = performance.getEntriesByType('navigation')[0];
            return {
                load_ms: Math.round(nav.loadEventEnd),
                content_paint_ms: Math.round(window.lastContentPaint) || null,
                scripts: [...new Set(performance.getEntriesByType('resource')
                    .map(entry => new URL(entry.name).pathname)
                    .filter(path => path.startsWith('/assets/') && path.endsWith('.js')))],
            };
        }""")
        entry = await page.locator("script[type=module][src]").first.get_attribute("src")
        entry_code = (WEB / "dist" / entry.lstrip("/")).read_bytes()
        scripts = [(WEB / "dist" / path.lstrip("/")).read_bytes() for path in metrics.pop("scripts")]
        print(json.dumps({
            "route": path, **metrics, "entry_bytes": len(entry_code),
            "entry_gzip_bytes": len(gzip.compress(entry_code)),
            "initial_script_gzip_bytes": sum(len(gzip.compress(script)) for script in scripts),
        }))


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

            icp_draft = await post(owner, "/api/requests", {"name": "Evidence research"})
            intake_url = f"/request/{icp_draft['id']}/intake"
            await owner.goto(intake_url)
            await expect(owner.get_by_label("Product name")).to_have_value("Evidence research")
            await owner.get_by_role("button", name="Generate ICP").click()
            await expect(owner.get_by_role("heading", name="ICP definition")).to_be_visible()
            await owner.get_by_role("radio", name="Quick", exact=True).check()
            await owner.get_by_label("Required business activity").select_option("manufacturer")
            await owner.get_by_label("Required company location").fill("India")
            await owner.get_by_role("button", name="Save draft").click()
            await expect(owner.get_by_text("Draft saved.")).to_be_visible()
            await owner.reload()
            await expect(owner.get_by_label("Required company location")).to_have_value("India")
            await expect(owner.get_by_role("radio", name="Quick", exact=True)).to_be_checked()
            await expect(owner.get_by_label("Required business activity")).to_have_value("manufacturer")
            await owner.get_by_role("radio", name="Standard", exact=True).check()
            await owner.get_by_role("button", name="Find matching companies").press("Enter")
            await expect(owner.get_by_role("heading", name="Request launched")).to_be_visible()
            await owner.goto(f"/request/{icp_draft['id']}")
            status = owner.get_by_role("status").filter(has_text="1 of 10 companies qualified")
            await expect(status).to_be_visible()
            assert "status:" in await status.aria_snapshot()
            evidence_company = owner.get_by_role("button", name="Evidence Fixture", exact=True)
            await expect(owner.get_by_role("columnheader", name="Company email")).to_be_visible()
            await owner.get_by_role("button", name="Filters", exact=True).click()
            await owner.get_by_label("Buyer", exact=True).select_option("missing")
            await expect(owner.get_by_text("No companies match", exact=True)).to_be_visible()
            await owner.get_by_label("Buyer", exact=True).select_option("found")
            await expect(evidence_company).to_be_visible()
            await evidence_company.press("Enter")
            evidence_drawer = owner.get_by_role("dialog", name="Evidence Fixture")
            await expect(evidence_drawer.get_by_role("button", name="Close", exact=True)).to_be_focused()
            source_button = evidence_drawer.get_by_role("button", name="Where the company name came from")
            await source_button.press("Enter")
            await expect(evidence_drawer.get_by_role("link", name="evidence.example", exact=True)).to_have_attribute(
                "href", "https://evidence.example/about",
            )
            await expect(evidence_drawer.get_by_text("Evidence Fixture provides commercial scheduling.")).to_be_visible()
            assert 'dialog "Source for the company name"' in await evidence_drawer.aria_snapshot()
            await owner.keyboard.press("Escape")
            await expect(source_button).to_have_attribute("aria-expanded", "false")
            await owner.keyboard.press("Escape")
            await expect(evidence_company).to_be_focused()

            await member.goto(f"/request/{icp_draft['id']}")
            await expect(member.get_by_text("Evidence Fixture")).to_have_count(0)

            await post(owner, "/api/compliance/suppressions", {"value": "hidden@evidence.example"})
            await owner.get_by_role("tab", name="Decision makers").press("Enter")
            contacts_panel = owner.get_by_role("tabpanel", name="Decision makers")
            await expect(contacts_panel.get_by_text("Reviewed ICP Contact", exact=True)).to_be_visible()
            async with owner.expect_download() as icp_export:
                await contacts_panel.get_by_role("button", name="This company (CSV)").press("Enter")
            icp_csv = (await (await icp_export.value).path()).read_text(encoding="utf-8-sig")
            assert "visible@evidence.example" in icp_csv and "hidden@evidence.example" not in icp_csv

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
            export = owner.get_by_role("button", name="Export", exact=True)
            await export.press("Enter")
            await expect(owner.get_by_role("group", name="Export format")).to_be_visible()
            assert 'button "CSV (.csv)"' in await owner.get_by_role("group", name="Export format").aria_snapshot()
            await owner.keyboard.press("Escape")
            await expect(export).to_be_focused()
            await export.press("Enter")
            async with owner.expect_download() as result:
                await owner.get_by_role("button", name="CSV (.csv)", exact=True).press("Enter")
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
            if os.getenv("QUARRY_BROWSER_STARTUP") == "1":
                await record_startup(await owner_ctx.new_page(), f"/request/{icp_draft['id']}")
        finally:
            await browser.close()
