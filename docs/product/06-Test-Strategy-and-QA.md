# Quarry Test Strategy and Quality Assurance

[Documentation index](../README.md)

| | |
|---|---|
| **Document** | What is tested, how, and what is still unverified |
| **Document revision** | 1.2 |
| **Last reviewed** | 2026-12-10 |

---

# 1. Quality goals

1. No regression in the core flow: describe an ICP, get leads, export.
2. Prevent cross-tenant access and unsafe outbound fetches.
3. Failures are visible to the user with a reason, never silent.
4. Every external service can be faked, so tests are fast, deterministic and independent of provider accounts.

# 2. Test pyramid

| Level | Tooling | Execution | What it covers |
|---|---|---|---|
| Backend unit and integration | pytest | CI and local runs | Pipeline, jobs, scoring, exports, LLM failure paths, auth and CSRF, ownership, SSRF, migrations, provider usage, outreach, watch, waterfall, compliance |
| Frontend component and page | Vitest and Testing Library | CI and local runs | Pages, dialogs, forms, states, accessibility behaviors |
| Static analysis | ruff, eslint | CI and local runs | Style and common defects |
| Build | `vite build` | CI and local runs | The production bundle compiles |
| Browser QA | Playwright and manual passes | Chromium in CI and locally | Account setup, request launch with synthetic results, keyboard lead drawer, CSV download and two-account sharing at desktop and phone widths |
| End-to-end against live services | None automated | n/a | **Gap**, see section 6 |

# 3. How the suite is built

* `tests/conftest.py` seeds throwaway environment variables, so no real credentials are ever used.
* The `db` fixture gives every test a fresh SQLite file.
* **All external calls are mocked or faked**: LLM, Serper, page fetches, SMTP, IMAP, CRM, enrichment
  providers. Each integration sits behind a port (an HTTP client protocol or a `CrmConnector`), and
  tests inject a fake.
* The frontend mocks the API module and asserts on roles, labels and visible states, not implementation details.
* Continuous integration runs Ruff, pytest, ESLint, Vitest, the web build, Chromium smoke tests, dependency audits and secret scanning.

To run the browser smoke test locally, build `apps/web` with `npm run build`. From `apps/api`, install Chromium with `uv run playwright install chromium` and run `uv run pytest -q tests/browser` with `QUARRY_BROWSER_SMOKE=1` in the environment. It starts a temporary SQLite database and API, serves the built web app with the production CSP, and substitutes synthetic pipeline results.

# 4. Coverage map

| Area | Evidence (test modules) |
|---|---|
| Authentication, cookies, CSRF, refresh rotation, password reset and SSE | `test_auth_cookies.py`, `tests/db/test_identity.py` |
| Ownership and request hardening | `test_flow_hardening.py`, `tests/db/test_hardening.py`, `test_dependencies.py` |
| Pipeline end to end | `test_pipeline.py` |
| LLM failure handling and retry | `test_llm_failures.py` |
| Scoring and exports | `test_scoring_and_export.py` |
| Durable jobs: retry, backoff, cancel, recovery and concurrent launch limits | `test_jobs.py`, `test_usage_cost.py` |
| SSRF guard, DNS pinning, redirects, MX and scraper response-size limit | `test_url_guard*.py`, `test_scraper_limits.py` |
| Database layer and migrations | `tests/db/*` including `test_migrations.py` |
| Email verification statuses, provenance, region, cost and usage, compliance | `tests/phase2/*` |
| Outreach logic, footer, flow, mailbox connection, watch, waterfall, integrations | `tests/p3/*` |
| Teams, request creation, CRM, invite email, background work | `tests/growth/*` |
| Deployment environment, encryption rotation, readiness and SQLite snapshot restore | `test_deployment_env.py`, `test_security_crypto.py`, `test_ops.py` |
| Personal AI and Serper keys, encryption, revisions, disconnect | `test_user_connections.py` |
| Six direct provider protocols, anonymous discovery, capability eligibility | `test_user_connections.py` |
| Concurrent user scopes, background reload and cleanup, missing connections | `test_connection_entrypoints.py` |
| New-account introduction, eligibility, terminal progress | `test_user_connections.py` |
| Account connection and introduction UI | `AIConnectionSettings.test.jsx`, `Profile.test.jsx`, `WelcomeTour.test.jsx`, `AuthContext.test.jsx` |
| Frontend pages and dialogs | `*.test.jsx` beside each page, including mailbox test connection and regression tests |
| Browser smoke and two-account sharing | `tests/browser/test_smoke.py` |
| Contrast across seven palettes and both themes | `contrast.test.js` covers primary and semantic status badges, accent text, buttons and the logo |

Pytest and Vitest reports record test counts and pass/fail status. Mocked transports verify application contracts. Live service checks cover provider compatibility, account entitlement and available credits.

# 5. Regression coverage

Browser QA covers these behaviors alongside automated checks where available.

| Area | Expected behavior |
|---|---|
| Database schema | The migration runner applies schema updates. A test checks for unique table names. |
| Mailbox setup | The setup form offers **Test connection** before saving. |
| Team invitations | Invitation email sends in the background. The response includes an `email_status`. |
| Error notifications | Toasts appear at the top and keep the primary action visible. |
| Dialogs on short screens | Primary actions stay visible in a sticky footer. |

## Quarry lead quality regression checks

The fixture suites exercise durable provider limits and sample admission, result summaries, evidence-aware filtering, named contact verification, delivery revalidation and restoration after erasure. Chromium exercises saved intake and required criteria, the result summary, keyboard focus in the review drawer, suppression-aware downloads and two-account sharing. Fixture-based results establish application behavior. Live search quality and provider billing need a separately measured trial.

### Cold mobile startup

Build the production frontend. From `apps/api`, set `QUARRY_BROWSER_SMOKE=1` and `QUARRY_BROWSER_STARTUP=1`, then run `python -m pytest tests/browser/test_smoke.py -q -s`. Chromium disables the cache and uses a 390 × 844 viewport, 100 ms latency, 200,000 bytes/s download, 93,750 bytes/s upload and 4× CPU throttling. The output includes compressed entry and initial JavaScript sizes, navigation load time and the latest largest-contentful-paint candidate where available.

| Route | Initial JavaScript, gzip | Navigation load | Largest content paint candidate |
|---|---:|---:|---:|
| Dashboard | 290 → 216 kB | 5.83 → 4.25 s | 5.98 → 5.32 s |
| Request details | 290 → 256 kB | 5.80 → 4.17 s | 6.77 → 5.94 s |

The compressed entry chunk fell from 290 to 213 kB after route splitting. The timings are single local fixture runs and can vary with host load.

# 6. Known gaps (not yet verified)

| Gap | Risk | Plan |
|---|---|---|
| Real-service coverage: the full pipeline with a live Serper key, request details and the lead drawer with real leads, email verification providers, outbound SMTP and IMAP, HubSpot, the live cost estimate and sample run | Mocks can drift from real provider behavior | A scripted smoke run per integration before hosting; record results |
| LLM extraction accuracy | Hallucinated or wrong contacts | Build a labelled set of 100 to 200 leads; track precision and bounce rate |
| Run duration and cost under load | Unknown capacity | Time real runs; record p50 and p95 |
| Sustained load and soak testing | Single-writer throughput under load is unmeasured | Time concurrent runs on the target host |
| External security testing | Hosted controls and integration paths need review | Test the hosted candidate before launch |
| Screen-reader and full-page accessibility audit | Browser keyboard checks and colour-token tests cover the core paths | Review the results table and lead drawer with assistive technology |

# 7. Release gate

Release approval requires the following checks.

1. `ruff` and `eslint` are clean.
2. `pytest` and `vitest` pass in CI.
3. `vite build` succeeds.
4. A schema change ships with a migration and a migration test.
5. A bug fix ships with a regression test that fails without the fix.
6. User-facing changes have been checked in a browser at desktop and phone width.

# 8. Manual test checklist (pre-release)

| Flow | Steps | Expected |
|---|---|---|
| Sign-up and login | Register, log out, log in, Google sign-in | Cookies set; protected pages load; logout clears them |
| Personal connections | Save Serper and AI keys, select from the OpenRouter catalogue or enter model IDs, replace and disconnect | Setup performs no search or inference. OpenRouter catalogue requests are anonymous. Key replacement clears selections and unsupported verification preserves them |
| Introduction | New password/Google signup, skip/finish, refresh, later resume, legacy login, stale tab | Six stops; account-owned progress; no automatic search, generation, request creation, or re-enrollment |
| Launch a run | Configure personal keys/models, then wizard, estimate, launch | 202, live progress, results appear, status Completed |
| Failure visible | Use a bad Serper key | Request Failed with a reason; partial leads kept |
| Enrichment retry | Force an LLM failure, press Retry | Lead updates in place |
| Export | CSV, XLSX, PDF from a request and a list | Files open; source-notice line present; suppressed contacts absent |
| Suppression | Add an address, enroll and export | Skipped at send and export |
| Outreach | Connect and test a mailbox, preflight, sequence, enroll, reply | Sends inside the window and cap; reply stops the contact |
| Unsubscribe | Open the footer link | Suppression entry and audit record created |
| Usage | Launch a run and open Account | Monthly runs, calls and estimated provider cost are shown |
| Team | Invite, accept, change role, share a list | Role limits enforced; teammate sees shared items |
| CRM | Connect HubSpot, push a list | 202 job; per-lead sync status updates |
| Erasure | Erase a person | Removed everywhere; audit entry written |
| Responsive | 1280x720 and phone width | No clipped actions; dialogs keep their footer visible |
