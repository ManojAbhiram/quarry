# TODOS

## Infrastructure

* Configure the hosted environment's TLS and HSTS, managed secrets, backup and retention schedules, and operator alerts.
* Test restore on the target host.

## Completed

### Verify CI secret scanning

GitHub Actions ran secret scanning on pull request #6 and in the subsequent develop CI run.

### Complete in-app account cleanup, export suppression and person erasure

Account deletion removes owned automation and integration data. Server exports, public API reads, lead webhooks and HubSpot pushes check suppression. Person erasure clears matching research, outreach history and stored webhook copies. External copies and backup restoration follow the operations runbook.
### Close the DNS-rebinding gap in the private-address guard (pre-hosting blocker)

**What:** Make the guard connect to the IP address it checked, so a DNS server that answers differently on the second lookup cannot redirect a request to an internal address.

**Why:** `app/core/url_guard.py` resolved a name to check it, then the HTTP client resolved the same name again before connecting. A hostile DNS server could answer with a public address the first time and `127.0.0.1` the second.

**Context:** Documented as a known limit in the `url_guard.py` module docstring. Closing it means pinning the resolved IP into the connection. It affects every guarded fetcher. Not needed for the local concierge pilot.

**Effort:** M
**Priority:** P2
**Depends on:** None. Must land before Quarry runs on any server.

**Completed:** 2026-11-08 on branch `fix/mx-and-dns-guard`. `GuardedAsyncClient` (httpx) wraps the connection pool's network backend so every connection is resolved, checked and made to the checked IP, with fallback to the next address; TLS still verifies against the real hostname. `safe_get` (requests) resolves each hop once and connects to the checked IP with the original Host header and TLS server name. All five modules now build `GuardedAsyncClient`. Confirmed with a live request to example.com on both paths. Remaining limits, documented in the module: Playwright's browser does its own DNS (checked, not pinned; Playwright is off by default), and a `GuardedAsyncClient` ignores environment proxy settings. The pinning reaches one private httpcore attribute (`_pool._network_backend`); `tests/test_url_guard_pinning.py` fails loudly if an httpx or httpcore upgrade removes it.

### Check MX addresses before the SMTP email probe

**What:** In `app/services/email_verification.py` (`_smtp_verify`, around line 62), resolve the MX host and refuse non-public addresses before connecting on port 25.

**Why:** A domain can publish an MX record that points at a private or loopback address, so the verifier would open a connection to an internal host. Impact is low: it only sends `EHLO`, `MAIL` and `RCPT`, and the result is reduced to a pass or fail reason.

**Context:** Found by the guard follow-up audit on 2026-11-08. Reuse `check_url`-style address validation from `app/core/url_guard.py`; add a test with an MX that resolves to `127.0.0.1` and `10.0.0.5`, copying `tests/test_url_guard.py`. It also helps with the pilot's accuracy numbers, since a refused private MX should read as invalid, not verified.

**Effort:** S
**Priority:** P3
**Depends on:** None.

**Completed:** 2026-11-08 on branch `fix/mx-and-dns-guard`. New `resolve_public()` in `url_guard.py`; `_smtp_verify` refuses a non-public MX and connects to the checked IP, not the hostname. 4 tests in `tests/test_url_guard_mx.py`.

### Extend the private-address guard to the other outbound fetchers (pre-hosting blocker)

**What:** Add `event_hooks={"request": [httpx_request_guard]}` to every `httpx.AsyncClient` that fetches company or scraped URLs outside `scraper.py`, and close the DNS-rebinding gap in `app/core/url_guard.py`.

**Why:** The scraper is guarded (`app/core/url_guard.py`), but the same exposure remains in the other fetchers. A hostile page or search result can still make these request internal addresses once Quarry is hosted.

**Context:** Found while fixing the scraper guard on 2026-11-08. Client call sites to wire: `app/services/tech_stack.py` (around lines 861 and 1209), `app/services/careers_tech_stack.py` (around lines 371, 485, 531 and 577) and `app/services/company_enrichment.py` (around line 114). Each is a one-line hook plus a test that a redirect to `http://169.254.169.254/` is refused, copying `tests/test_url_guard.py`. Not needed for the local concierge pilot.

**Effort:** M
**Priority:** P2
**Depends on:** None. Must land before Quarry runs on any server.

**Completed:** 2026-11-08 on branch `fix/guard-other-fetchers`. Hook added to all 3 clients in `tech_stack.py`, all 4 in `careers_tech_stack.py`, and the LinkedIn fetchers in `company_enrichment.py` and `product_similarity.py` (found by auditing every outbound call); 18 new tests. Fixed first-party endpoints (Serper, Google OAuth, outbound SMTP) were deliberately left alone. The DNS-rebinding half was split into its own item above.

### Block private and internal addresses in the scraper (pre-hosting blocker)

**What:** Add a single `safe_fetch()` for all scraper requests that refuses loopback, private, link-local and cloud-metadata addresses, and caps response size.

**Why:** `apps/api/app/services/scraper.py` fetches whatever URLs search results and crawled directories return, and a grep found no private-IP guard. On a founder's laptop the risk is low; once Quarry is hosted, a hostile page could make it fetch internal services (SSRF).

**Context:** Found by /plan-ceo-review on 2026-11-08, decision R4. The flow audit (`reports/Quarry lead flow business audit.md`) listed this as an open question because it never read `scraper.py`. Verify first by reading the redirect handling too, since a public URL can redirect to an internal one. Prove the fix with a test that `http://127.0.0.1`, `http://169.254.169.254` and a redirect to either are all refused. Not needed for the 3-person concierge pilot, which runs locally.

**Effort:** M
**Priority:** P2
**Depends on:** None. Must land before Quarry runs on any server.

**Completed:** The address and redirect guard landed on 2026-11-08. The scraper now also streams HTTP responses with a per-response limit of 2 MiB by default. The optional Playwright fallback checks rendered HTML size before parsing. Browser network isolation remains on the roadmap.

## Deferred from /qa on 2026-11-09 (develop, after merging roadmap phases 1-4)

### Test the connection when a mailbox is connected (DONE: `POST /api/outreach/mailboxes/test`)

**What:** `POST /api/outreach/mailboxes` saves any SMTP/IMAP settings, including an unreachable host such as `smtp.invalid`, with no check. Add a "Test connection" step (SMTP login, IMAP login) before saving, and show the result in the dialog.

**Why:** A mistyped host or password is only discovered when a sequence fails to send. **Severity:** Low. **Found by:** /qa, report in `.gstack/qa-reports/run-20261109T110620Z/`.

**Priority:** P2

### Team invite blocks the request while SMTP is tried (DONE: background send, `email_status`)

**What:** `POST /api/orgs/{id}/invites` awaits the email send, so a failing SMTP setup makes the request take about 4 seconds before it returns the link. Send in the background and return the link immediately (the `emailed` flag would then need to become an async status).

**Severity:** Low. **Priority:** P3

### Toasts cover the action they report on (DONE: toasts moved to the top)

**What:** Error toasts appear bottom-right and can overlap the primary button of the form above (seen on Integrations > Add webhook). Consider placing them above the fold or offsetting them from form actions.

**Severity:** Low (cosmetic). **Priority:** P3

### No schema migrations: existing databases do not get new columns (DONE: `app/db/migrations.py`)

**What:** Tables come from `create_all`, which never alters an existing table. Use the versioned migration runner for schema changes and keep table names unique across feature modules.

**Priority:** P1 before hosting. **Depends on:** None.

### Real-service coverage not exercised

Not tested in a browser or against live services: the full pipeline run (needs a Serper key), request details and lead drawer with real leads, email verification providers, outbound SMTP/IMAP, HubSpot, and the cost estimate and sample run. These are covered only by mocked automated tests.

## From /qa on 2026-11-09 (second pass: sidebar and next-tasks)

### Dialog action buttons scroll out of view on short screens (DONE: sticky footer in Outreach dialogs)

**What:** In the Connect mailbox dialog at 1280x720 (especially after Test connection adds result rows), the dialog is capped at 648px and scrolls, so Cancel and Connect sit below the fold. Make the dialog footer sticky.

**Severity:** Low. **Priority:** P3. **Found by:** /qa, `.gstack/qa-reports/run-20261109T134911Z/`.

### Verify shared requests and lists with a teammate (DONE)

The Chromium smoke test creates two accounts, accepts an organization invite in the second account, and opens the shared request and list at phone width. The test uses the real API and a temporary SQLite database.
