# Quarry lead quality implementation plan

**Goal** Produce more correctly matched companies and contacts per run, explain shortfalls, and preserve the evidence behind every result that reaches a reviewer.

**Baseline** `develop` at `f814b1f`

**Architecture** Keep Serper, the existing AI adapters, the durable job queue, and SQLite. Use search results to find candidate companies, check the company and its evidence, then spend on deeper enrichment and named contacts. Persist the results, counts, and safe failure reasons together so the UI and API describe the same run.

**Stack** FastAPI, Python, SQLAlchemy, SQLite, httpx, React, pytest, Vitest, and Playwright.

**Source** [End-to-end assessment](../../../reports/Quarry%20end-to-end%20flow%20assessment.md) · [System design](../../product/02-System-Design.md) · [Testing and QA](../../product/06-Test-Strategy-and-QA.md)

## Implementation order

| Order | Implement | Result |
|---|---|---|
| 1 | Accurate outcomes for full, short, empty, and failed runs | An upstream failure has a clear reason and an honest result count. |
| 2 | First-party company evidence and earlier ICP filtering | Reviewers see fewer false matches, and rejected companies use fewer calls. |
| 3 | Per-run call limits and provider accounting | A slow or expensive run stops within its budget and preserves saved results. |
| 4 | Reliable model output and sanitized diagnostics | Malformed answers become visible stage errors. Logs contain useful metadata and omit response bodies. |
| 5 | Selected decision-maker email enrichment and verification | The user can find a missing work email and see what was checked. |
| 6 | Evidence and review controls in results, exports, and handoffs | The same information guides decisions in the browser, CSV and CRM. |
| 7 | A labelled regression set and measurement | Changes to search, models, or filtering can be compared on quality and cost. |
| 8 | Connection readiness, ICP review, and bounded sample runs | Users can correct missing setup and preview what a real run will do before spending more credits. |
| 9 | Watch freshness, scheduler isolation, and inbound mailbox health | Signals explain what changed and when. Slow scans cannot delay scheduled sends and follow-ups wait for a healthy inbox. |
| 10 | Browser intake reliability, accessibility, and performance baselines | Users can resume the request flow and work through results on a keyboard or slower device. |
| 11 | Restore rehearsal and external-copy handling | A restored backup can be checked safely and operators know which destinations need follow-up after erasure. |

Land Tasks 1–4 first. Add Task 8 to the next research-flow change because it exposes those improvements before launch. Implement Tasks 5–7 once the company evidence and run budget are in place. Task 9 follows the outreach claim rules from Task 6. Tasks 10 and 11 can proceed once their affected UI and persistence contracts are stable.

### Coverage against the assessment

| Assessment area | Plan coverage |
|---|---|
| Q1 and Q2. Evidence, qualification, and honest outcomes | Tasks 1, 2, 6, and 8 |
| Q3. Attempt budgets, monthly totals, and cost | Tasks 3 and 8 |
| Q4. Configurable outbound destinations | Tasks 6 and 9 |
| Q5. Named contacts, verification, and send approval | Tasks 5, 6, and 9 |
| Q6. Duplicate submission risk, slow scheduler, and stale inbox | Tasks 6 and 9 |
| Q7. Model capability, diagnostics, and data sent for inference | Task 4 |
| Q8. Current CRM workspace permissions | Task 6 |
| Q9. Intake reliability, accessibility, and startup performance | Tasks 7, 8, and 10 |
| Signals, backup restoration, and external records | Tasks 9 and 11 |

## Boundaries for this pass

- Use the account owner's configured keys. Consume provider calls only after a user starts a run or explicitly requests a lookup.
- Use synthetic fixtures and fake provider responses for development and CI. The fixture suite must run without paid accounts, inboxes, or a hosted deployment.
- Preserve request status values, existing response fields, export formats, and old SQLite records. Add optional JSON fields through the existing document models. Use the migration runner if a structural change becomes necessary.
- Treat search snippets, model output, and scraped text as claims until the relevant source supports the field. Missing evidence produces an unknown value or a visible review state.
- Apply suppression before lookup and at handoff. Keep personal data, API keys and raw provider payloads out of routine diagnostics. Keep the existing erasure paths aware of any new contact evidence.
- Start with Serper. Use the benchmark in Task 7 to assess Exa for discovery before adding a production provider route.

## Task 1 — Make run outcomes accurate

**Files** `apps/api/app/services/leads.py`, `apps/api/app/services/llm.py`, `apps/api/app/services/pipeline_jobs.py`, `apps/api/app/db/requests.py`, `apps/api/app/api/leads.py`, and `apps/web/src/pages/RequestDetails.jsx`. Tests in `apps/api/tests/test_pipeline.py`, `apps/api/tests/test_flow_hardening.py`, and `apps/web/src/pages/request-details/RequestDetails.test.jsx`.

**Data contract** Add an optional `result_summary` to the request document and expose it on the owned status and result responses. Fields are `outcome`, `requested`, `accepted`, `needs_review`, `excluded`, and `reason_codes`. Counts are nonnegative integers computed from unique final dispositions. Use `complete`, `partial`, `empty`, and `failed` for `outcome`. Make reason codes stable, starting with `provider_rate_limited`, `provider_credentials`, `provider_unavailable`, `invalid_model_output`, `no_qualified_companies`, and `budget_exhausted`. Translate them into user-facing copy at the display boundary.

| Actual result | Request status | Display |
|---|---|---|
| Target reached | `Completed` | `25 of 25 companies qualified` |
| Some qualified companies, target missed | `Completed` | `8 of 25 companies qualified`, followed by the stop reason if known |
| Search and qualification succeeded, zero qualified | `Completed` | `No companies matched` |
| Essential provider stage failed, zero qualified | `Failed` | The actionable provider or stage error |

- [ ] **Write failing pipeline tests.** A valid search result plus a classifier rate limit with no usable rows yields `Failed` with `provider_rate_limited`. An empty successful search yields `outcome=empty`. Search succeeds for one query and fails for another, and the surviving qualified lead is saved with `outcome=partial`. Rerunning status assembly leaves the same counts.
- [ ] **Propagate failures through the pipeline.** At `process_serper_results_batch` keep unclassified and failed rows distinct from actual directory results. At `_fetch_all_serper_results` retain safe failure categories for individual queries alongside successful rows. Map the existing `ProviderError` categories to actionable display messages. Preserve accepted rows and keep optional competitor or signal failures separate from essential discovery failure.
- [ ] **Persist and surface the summary.** Extend the existing request update to save status, duration and summary in one write. Return it from polling and results. Render the cases above on the request details screen. Read older requests using their existing status and result count. Verify that deleted and cancelled requests keep their existing behavior.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/test_pipeline.py tests/test_flow_hardening.py -q`. From `apps/web`, run `npm test -- src/pages/request-details/RequestDetails.test.jsx`. Expect the new cases and existing lifecycle cases to pass.

**Suggested commit** `fix: report lead discovery outcomes accurately`

## Task 2 — Ground company results in first-party sources

**Files** `apps/api/app/services/leads.py`, `apps/api/app/services/scraper.py`, `apps/api/app/services/llm.py`, `apps/api/app/core/discovery_quality.py`, `apps/api/app/provenance.py`, `apps/api/app/db/leads.py`, and `apps/api/app/db/lead_enrichments.py`. Tests in `apps/api/tests/test_pipeline.py` and `apps/api/tests/phase2/test_provenance_region.py`.

**Contract** Use the existing provenance map. Extend new observed entries with `evidence_text` and `evidence_status="observed"` alongside `source_url`, `retrieved_at`, and `method`. When an explicitly estimated field is useful, set `evidence_status="inferred"` and keep it out of hard-filter decisions. Use `evidence_status="provided"` for explicit user input. A legacy URL with no evidence marker is a source reference. Only mark a value observed when the cited source supports that exact field.

- [ ] **Write failing evidence and filtering tests.** An official About page supports the observed company name. An unsupported headcount stays unset. Two directory results for the same confirmed domain yield one accepted company. A confirmed out-of-region company makes zero decision-maker calls. A company with unknown location under a required region goes to review. A user-supplied company with no fit assessment shows “Provided by user”.
- [ ] **Retrieve a bounded set of official pages.** For a promising unique candidate, reuse `scrape_url_with_discovery` and its existing guarded client. Pass the official homepage and at most two relevant About, Contact, or Team pages through to extraction. Reuse existing response, timeout, and concurrency limits. Preserve the final page URL for each evidence item. Use a search snippet as a discovery clue and keep any unconfirmed candidate available for review with a reason.
- [ ] **Validate fields before saving.** Pass short source-labelled evidence to the model. For every observed field, verify that its excerpt exists on the selected source after normalizing whitespace and case, and that it supports the claimed field. Use deterministic extraction for fields such as mailto links and registered organization names where available. For numeric values normalize units and ranges before comparing. Keep named work contact claims separate from company facts. Store only a bounded excerpt and useful source metadata.
- [ ] **Apply qualification before contact work.** Reuse canonical-domain deduplication and the existing publication, junk and seller exclusions. Apply explicitly required geography and other structured constraints before signal, person, or email lookups. Run enrichment for accepted companies only. Keep review candidates separate from the qualified target count and record the reason. Carry first-party evidence into the resulting lead and enrichment rows without changing the public company record based on private user input.
- [ ] **Check record lifecycle.** Person erasure must remove any new evidence fragments that explicitly reference the erased address. Scope the deletion to the owning account and preserve unrelated company evidence. Confirm lead deletion and request retry continue to use existing persistence paths.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/test_pipeline.py tests/phase2/test_provenance_region.py tests/phase2/test_compliance.py -q`.

**Suggested commit** `feat: qualify companies using source evidence`

## Task 3 — Bound search, AI, and enrichment calls

**Files** `apps/api/app/usage.py`, `apps/api/app/services/serper.py`, `apps/api/app/services/ai_providers.py`, `apps/api/app/services/pipeline_jobs.py`, `apps/api/app/jobs.py`, `apps/api/app/api/usage.py`, and `apps/api/app/core/config.py`. Tests in `apps/api/tests/phase2/test_usage_cost.py`, `apps/api/tests/test_connection_entrypoints.py`, and `apps/api/tests/test_jobs.py`.

**Contract** Extend the existing tracked run with the configured limits and actual counters. Report `attempted`, `succeeded`, and `cached` calls by provider and stage, and provider-reported input/output tokens when present. Use a typed budget-stop reason and carry it into Task 1's result summary. Label dollar figures as estimates unless based on a reconciled charge.

- [ ] **Write failing budget tests.** Set the search limit to three and start five mock calls concurrently. Exactly three reach the transport. Retrying one failed request consumes another attempt within that same limit. A resumed job cannot erase previously reserved spend. A second user's run has independent accounting. Exhaustion after one saved lead produces a partial result and never starts more external calls.
- [ ] **Configure finite limits and reserve before calling.** Introduce operator-controlled limits for search attempts, model attempts, and elapsed run time. Select defaults that accommodate the estimator's expected range for common runs, then expose the actual cap in the estimate response. Reserve against the appropriate run before scheduling external work. Persist reservations for billable operations using the existing job/usage storage so an interrupted retry stays within the cap. Use per-call output-token limits and track actual tokens as available. Keep dollar estimates separate from hard call limits.
- [ ] **Use Serper efficiently.** In the existing client allow optional country and language from structured request fields, passing `gl` and `hl` when known. Preserve default behavior for old drafts. Reuse a client during the run, pass the owner key on each request, and bound retries for temporary failures with the same budget. Deduplicate identical queries for matching locale within a run when allowed by the provider's terms. Record cached results separately from transport calls.
- [ ] **Cover the full budget boundary.** Use a single configured candidate-processing limit in discovery. Wire or retire the unused `MAX_LEADS_TO_PROCESS` setting and document which work the limit covers. Keep the requested target visible and report a budget stop as a shortfall. Enforce per-call output limits for models and apply an input-token reservation when the adapter can estimate it conservatively. Distinguish estimated tokens from provider-reported usage. Add optional per-account monthly call limits on top of the same durable reservation mechanism. Keep the existing BYOK launch behavior when a monthly limit is unset. For configured limits, show the remaining allowance before launch and reconcile across concurrently running jobs.
- [ ] **Extend the usage UI where the estimate appears.** Show the expected usage range, configured ceiling, and the stage where the run stopped. Keep the current personal credential flow and compatibility fields. Use truthful labels for estimated cost, attempted calls, and provider-reported usage.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/phase2/test_usage_cost.py tests/test_connection_entrypoints.py tests/test_jobs.py -q`.

**Suggested commit** `feat: enforce per-run provider budgets`

## Task 4 — Validate model outputs and make diagnostics useful

**Files** `apps/api/app/services/ai_providers.py`, `apps/api/app/services/llm.py`, and existing provider tests in `apps/api/tests/test_user_connections.py` and `apps/api/tests/test_pipeline.py`.

- [ ] **Write failing model tests.** A malformed response yields a stage-level `invalid_model_output` with no accepted row from that response. A fixture containing a unique sensitive marker proves it is absent from logs. A capability profile for a reasoning model omits unsupported parameters. A model with confirmed schema support receives the expected schema request and still passes local validation.
- [ ] **Extend the fixed provider adapters.** Use reviewed capability information for each provider/model family. Request native structured output only for explicitly supported combinations. Keep a validated compatibility path for other configured models. Use existing parsing helpers and validate required fields, enum values, URLs and numeric ranges before propagating results. Treat text from webpages and uploaded documents as evidence data.
- [ ] **Limit model inputs by purpose.** Company classification, ICP scoring, and signal summarization should use company facts and short supporting excerpts. Strip unrelated names, contact addresses, and user-supplied secrets from those payloads. Use minimal identity fields only where the task genuinely requires person-level evidence. Apply the reviewed provider and data-use rules for those calls. Test the outbound payload with synthetic contact markers.
- [ ] **Emit sanitized structured diagnostics.** Replace raw response previews with stage, provider ID, safe error category, request ID, duration, attempts, and token counts. Separate rate limits, invalid credentials, unsupported model settings, and malformed results. Respect the existing single-attempt inference contract. Route recovery through the job behavior or a clear user retry action. Keep model IDs and provider credentials in their current owner scopes.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/test_user_connections.py tests/test_pipeline.py tests/test_connection_entrypoints.py -q`.

**Suggested commit** `fix: validate AI extraction and redact failed responses`

## Task 5 — Add explicit named-contact lookup and reliable verification

**Files** `apps/api/app/waterfall/api.py`, `apps/api/app/waterfall/service.py`, `apps/api/app/waterfall/providers.py`, `apps/api/app/verification/local.py`, `apps/api/app/verification/service.py`, `apps/api/app/verification/types.py`, `apps/api/app/db/decision_makers.py`, `apps/web/src/api.p3.js`, and `apps/web/src/pages/request-details/DecisionMakersPanel.jsx`. Tests in `apps/api/tests/p3/test_p3_waterfall.py` and `apps/api/tests/phase2/test_email_verification_status.py`.

- [ ] **Write failing verification and ownership tests.** A selected contact operates on that contact only. A contact from another lead or account gets the usual 404 and makes zero provider calls. A suppressed email is never written. A provider result with only a generic or personal address stays unconfirmed. A transient DNS error is inconclusive, a Null MX produces an invalid mail route, and a valid implicit A/AAAA route can receive a domain-level result. Replacing an email invalidates checks for the previous address.
- [ ] **Extend the existing waterfall endpoint.** Accept an optional `decision_maker_id` on the current lead waterfall API, preserving the existing lead-level form. Reuse the existing owner lookup. Expose a row-level **Find work email** action when the owner has configured a supported finder, starting with the Hunter adapter. Show that the action may use provider credits, show progress and return evidence or a no-match reason. Keep results for individual contacts separate from general inboxes. Give a candidate from raw untyped provider address arrays an unconfirmed state so it cannot masquerade as a known work address.
- [ ] **Persist the finder and verification evidence together.** Keep address type, finder/source, source URL when provided, and observation time separate from deliverability. Reuse `VerificationResult.lead_fields()` for the reason, method, timestamp and catch-all flag. A syntax or domain-level check can produce **Likely**. A catch-all or inconclusive result shows **Unconfirmed** in the UI using the existing `risky` machine status. Use **Verified** only when the available check supplies mailbox-level confirmation. Preserve legacy fields with their existing response mapping.
- [ ] **Apply suppression and version checks before writing.** Load the relevant ledger and recheck the contact and address when saving, including if a user edited or erased the contact while the lookup was in progress. Save outcomes for the exact checked address, and invalidate prior claims when the address changes. Repeated UI clicks should join one in-flight lookup or reuse a fresh result for the same contact, address, and provider.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/p3/test_p3_waterfall.py tests/phase2/test_email_verification_status.py tests/phase2/test_compliance.py -q`. From `apps/web`, run `npm test -- src/pages/request-details/RequestDetails.test.jsx` after adding the row interaction assertions.

**Suggested commit** `feat: find and verify selected work contacts`

## Task 6 — Carry evidence and review state into handoffs

**Files** `apps/web/src/components/Provenance.jsx`, `apps/web/src/pages/request-details/DecisionMakersPanel.jsx`, `apps/api/app/api/leads.py`, `apps/api/app/api/lists.py`, `apps/api/app/outreach/api.py`, `apps/api/app/outreach/service.py`, `apps/api/app/crm/jobs.py`, `apps/api/app/api/integrations.py`, `apps/api/app/integrations/webhooks.py`, and `apps/api/app/crm/hooks.py`. Reuse the existing export and ownership helpers. Keep the UI/export work and outbound authorization work in separate commits.

- [ ] **Write failing handoff tests.** An observed field shows its page and excerpt. A legacy URL-only row shows a source reference. An unconfirmed contact stays in review. An approved contact suppressed after enrollment is skipped at send time. Concurrent ticks claiming the same enrollment and step make one fake SMTP submission. A simulated uncertain delivery stays on hold when the scheduler retries. A shared list unshared after a CRM job was queued makes zero connector writes.
- [ ] **Expose the information at the decision point.** For each relevant contact row display source, verification state and date, and whether it needs review. Keep the score label meaningful for known-company requests. In server exports reuse the existing provenance and verification fields. Where the format supports them, include evidence status and time. Keep downloadable spreadsheet cells escaped and allow older rows without these fields to export normally.
- [ ] **Gate automated outreach.** For selected lead contacts, resolve the current owner-scoped records on the server and use their stored address and verification metadata. Require explicit approval for the current address and sequence. Keep missing, stale, generic, catch-all, and ambiguous records in review for the automated path. Recheck suppression and approval before a follow-up. Keep verification separate from permission to contact.
- [ ] **Reserve each send step.** Use one durable claim per enrollment ID and step index before SMTP submission, with a stable message identifier. Mark it sent on known acceptance. On a definite transient rejection, use the existing bounded retry rules. Hold an interrupted or ambiguous submission for reconciliation. Prevent subsequent steps until it is resolved. Store a minimal attempt record through the existing SQLite transaction and deletion paths.
- [ ] **Revalidate queued external handoffs.** Reuse the existing personal/list sharing rules and team membership helper to confirm current list access and an eligible role when a CRM job begins. Intersect the originally queued IDs with the current list and apply suppression to each result. End stale work with a clear reason and clear unfinished statuses. Use the existing guarded outbound transport for configurable webhook clients and verify wiring with fake clients.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/phase2/test_compliance.py tests/p3/test_p3_outreach_flow.py tests/p3/test_p3_integrations.py tests/growth/test_crm.py -q`. From `apps/web`, run the request-details tests and the CRM/outreach tests covering the affected screens.

**Suggested commits** `feat: surface lead evidence in review and exports` and `fix: recheck contact and workspace eligibility before handoff`

## Task 7 — Add repeatable quality measurement

**Files** Reuse `apps/api/tests/test_pipeline.py` and `apps/api/tests/browser/test_smoke.py`. Add `apps/api/tests/fixtures/lead_quality_cases.json` only if the current fixtures cannot reasonably hold the labelled cases.

- [ ] **Create an offline evaluation set.** Include an official company, a valid branch, a mistaken same-name company, a directory, an out-of-region business, a stale person role, an unsupported headcount and a provider failure. Store expected company domain, required ICP constraints, acceptable sources and expected review/reject reason. Use synthetic records with no actual contact data.
- [ ] **Run the browser flow with the existing test harness.** From a signed-in test account launch an intake request, see the correct result count or shortage, open source evidence, review a contact and export the result. Assert that a suppressed contact is absent and a second account cannot access private results. Keep the fake provider fixtures and temporary SQLite used by CI.
- [ ] **Record baseline metrics for review.** Report accepted unique companies, correct domain and current-role precision, evidence coverage, decision-maker calls per accepted company, search/model counts, time to first accepted row and total run duration. Present found email count and eligible verified contact count separately.
- [ ] **Prepare the provider trial.** Use 48 paired search intents for broad ICP, local, exact-name and signals, with 12 cases in each group. Keep the region, language, and top-10 limit comparable. Run Serper as the baseline and Exa as the discovery challenger after checking the active credits and allowed data use. Inspect source fidelity before comparing speed. Consider routing a stage differently only if the trial yields at least 15% more accepted companies at similar cost, or at least 20% lower cost per accepted company at similar accuracy. Treat these thresholds as proposed pilot gates.
- [ ] **Extend the comparison to one stage at a time.** Prepare a small open place-data fixture for local seed evaluation, including one branch and one duplicate brand. Use the same confirmed domains to compare first-party fetch evidence, model structured output, and the selected-contact verification result. Add an explicit field for reviewer minutes. Leave the production provider choice tied to measured accepted output and approved storage terms.

**Suggested commit** `test: measure lead quality with labelled fixtures`

### Paired discovery trial inputs

Each table cell is one query. Submit the same text and top-10 limit to both providers. Use English and the listed market where each API supports an equivalent locale. Record any unsupported locale control with the result. For signals, append an identical as-of date to both providers' queries and record it with the run.

| Market | Broad ICP | Local | Exact company | Signals |
|---|---|---|---|---|
| IN | industrial pump manufacturers India | industrial pump suppliers Pimpri-Chinchwad | Kirloskar Brothers official website | India industrial pump manufacturers expanding production |
| IN | pharmaceutical packaging manufacturers India | pharmaceutical packaging manufacturers Hyderabad | ACG Capsules official website | India pharmaceutical packaging companies opening plants |
| IN | commercial rooftop solar installers India | commercial solar installers Coimbatore | Tata Power Solar official website | India commercial solar installers winning industrial projects |
| US | specialty ingredient distributors US | specialty ingredient distributors Chicago | Prinova official website | US ingredient distributors opening warehouses |
| US | industrial automation integrators US | industrial automation integrators Detroit | Rockwell Automation official website | US automation integrators hiring controls engineers |
| US | cold chain logistics providers US | cold storage operators Fresno | Lineage official website | US cold storage operators opening distribution centers |
| GB | electric vehicle fleet charging providers UK | fleet charge point installers Birmingham UK | EO Charging official website | UK fleet charging providers announcing contracts |
| GB | water quality monitoring equipment suppliers UK | water monitoring suppliers Manchester | Palintest official website | UK water monitoring companies winning utility contracts |
| CA | mine safety equipment suppliers Canada | mining safety suppliers Sudbury | MineSense official website | Canada mining technology companies hiring field engineers |
| CA | commercial heat pump installers Canada | commercial heat pump contractors Vancouver | Trane Canada official website | Canada commercial HVAC contractors winning retrofit projects |
| AU | irrigation control system suppliers Australia | irrigation system suppliers Mildura | Rubicon Water official website | Australia irrigation technology providers winning contracts |
| AU | industrial water treatment equipment suppliers Australia | industrial water treatment suppliers Perth | Osmoflo official website | Australia water treatment operators announcing new facilities |

Record case ID, query group, locale, provider, result rank, canonical domain, official evidence URL, disposition, reviewer minutes, latency, billable calls, and any locale or result-limit discrepancy. Review canonical-domain matches and source quality before unblinding the provider. For local seed comparison, take the first accepted headquarters and branch from the labelled set and add a duplicate brand record. Replay the same confirmed domains at each later stage while substituting only that stage's provider. Compare contact accuracy from reviewed official role evidence and record address eligibility separately from addresses found.

From `apps/api`, prepare all cases without sending any requests.

```powershell
python -m app.search_trial ../../docs/superpowers/plans/2026-12-10-quarry-lead-quality.md --as-of 2026-12-10
```

For a live pilot, confirm that both accounts have usable credits and can retain result links for review. Supply `SERPER_API_KEY` and `EXA_API_KEY` through the environment or the untracked API env file. Add `--execute --limit 1 --output <new-directory>` to run one pair. Omit the limit to run all 48 pairs in a new directory. Serper receives the market and English language parameters. Exa receives the market via `userLocation` and uses the same English query text. The tool stops on the first failed call and preserves completed attempts. Share only `review.csv` with reviewers. Keep `provider-key.json` until they finish, then join the labels with `attempts.jsonl` and use provider statements for charged usage. Source labels are unrelated to the paid provider account credentials.

The synthetic stage baseline uses `apps/api/tests/fixtures/lead_quality_places.json` for the headquarters, branch, duplicate brand, and same-name company. The named-contact baseline uses the same accepted domain for profile-role validation and selected-contact verification. The printed fixture result includes search and model attempts, time to the saved accepted row, end-to-end stage duration, first-party coverage, and found versus eligible addresses. Real-world precision and cost still require the measured pilot.

## Task 8 — Improve setup readiness, intake criteria, and sample runs

**Files** `apps/api/app/api/connections.py`, `apps/api/app/api/usage.py`, `apps/api/app/schemas/request_intake.py`, `apps/api/app/usage.py`, `apps/web/src/pages/profile/AIConnectionSettings.jsx`, `apps/web/src/pages/NewRequest.jsx`, and `apps/web/src/components/CostAndUsage.test.jsx`. Extend `apps/api/tests/phase2/test_usage_cost.py`, `apps/api/tests/test_connection_entrypoints.py`, `apps/web/src/pages/profile/AIConnectionSettings.test.jsx`, and `apps/web/src/pages/NewRequest.test.jsx`. Follow the existing [provider metadata policy](../../provider-metadata-policy.md).

- [ ] **Write failing readiness and sample tests.** Saving credentials, opening Profile, and loading a draft make zero inference or search calls. A missing AI model or Serper key shows the right setup action and spends no sample allowance. A successful explicit sample uses one query-generation call and at most one search. Two clicks against the final daily slot admit one sample. Provider-limit and invalid-key fixture responses yield distinct, redacted reasons.
- [ ] **Show readiness evidence.** Reuse the current connection status and model selection responses. Distinguish saved credentials, selected models, public catalogue availability, and the outcome of the last explicit run. Scope any recorded outcome to the same connection revision. Preserve the existing metadata allowlist and setup's zero-inference behavior. Point the user to the precise Profile section for a missing input.
- [ ] **Make the hard criteria reviewable.** Add optional explicit required flags to the existing structured ICP input for criteria the filter can evaluate, starting with supported location and industry. Display whether each is required or preferred before launch. Map older ICPs to preferred unless they have explicit required criteria. Keep unknown evidence in the Task 2 review state. Reuse request intake serialization so a saved draft and the launched run agree on the chosen flags.
- [ ] **Use the existing sample as the bounded account check.** Keep it user-initiated and show that it may use the configured AI and search credits. Validate readiness before reserving a sample slot. Reserve the slot and track provider attempts through Task 3 so concurrent requests share the limit. Return the actual sample usage and action needed for each failure. Display returned links as sample candidates and leave company qualification to the full run.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/phase2/test_usage_cost.py tests/test_connection_entrypoints.py -q`. From `apps/web`, run `npm test -- src/pages/NewRequest.test.jsx src/pages/profile/AIConnectionSettings.test.jsx src/components/CostAndUsage.test.jsx`.

**Suggested commit** `feat: explain research readiness and bound sample runs`

## Task 9 — Make watches and scheduled follow-ups trustworthy

**Files** `apps/api/app/p3/wiring.py`, `apps/api/app/watch/signals.py`, `apps/api/app/watch/searches.py`, `apps/api/app/watch/api.py`, `apps/api/app/watch/ports.py`, `apps/api/app/outreach/inbound.py`, `apps/api/app/outreach/service.py`, `apps/api/app/outreach/dnscheck.py`, `apps/api/app/p3/config.py`, `apps/web/src/pages/Watch.jsx`, and `apps/web/src/pages/Outreach.jsx`. Tests in `apps/api/tests/p3/test_p3_watch.py`, `apps/api/tests/p3/test_p3_outreach_flow.py`, `apps/api/tests/p3/test_mailbox_connection.py`, and `apps/web/src/pages/Outreach.mailboxtest.test.jsx`.

- [ ] **Write failing freshness and scheduler tests.** The initial scan creates a baseline. A repeated unchanged scan creates no duplicate and a failed scan preserves the last successful snapshot. A slow signal scan leaves send, delivery and inbound ticks runnable. A previously contacted person gets no follow-up when the inbox poll is stale or failed. A reply received in the next healthy poll stops that enrollment before it becomes due again.
- [ ] **Track scan and alert coverage.** Keep each watch owned by its user. Expose last attempt, last success, scanned-domain count, active limit, and safe failure state in the Watch view. Attach source URLs and observation timestamps to new signals. Prefer a documented employer career page or public ATS feed when the official board is known. Use stable external job IDs where available, and keep hiring evidence separate from buyer intent. Describe saved searches as filters on stored leads. Track delivery status per enabled channel so retries address the failed channel without duplicating a successful alert.
- [ ] **Isolate periodic work.** In the existing one-process scheduler use independent, cancellable ticks for sending, webhooks, inbound polling and slow research. Permit one active tick of each kind per process. Preserve the ordering of signal scans and saved-search alerts when both are due. Reuse Task 6's claims to guard duplicate sends. Route configurable HTTP destinations through the guarded transport and expose redacted failures to the operator.
- [ ] **Require fresh inbound health for follow-ups.** Persist the last *successful* IMAP poll separately from the last attempt. With the existing five-minute poll cadence, start with a configurable 15-minute freshness window. Hold automated follow-ups on missing, stale, or failed inbound state. Resume only after a healthy poll and a fresh reply, suppression and approval check. Show the reason on the mailbox and affected sequence. For hosted automated sequences, validate the configured public HTTPS unsubscribe origin and sender postal address before activation. Keep DNS preflight labelled as record checks, and verify actual message alignment on an owned test inbox during live acceptance.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/p3/test_p3_watch.py tests/p3/test_p3_outreach_flow.py tests/p3/test_mailbox_connection.py -q`. From `apps/web`, run `npm test -- src/pages/Outreach.mailboxtest.test.jsx`.

**Suggested commit** `fix: show watch freshness and pause stale-inbox follow-ups`

## Task 10 — Test the browser flow users actually take

**Files** `apps/api/tests/browser/test_smoke.py`, `apps/web/src/pages/NewRequest.test.jsx`, `apps/web/src/pages/request-details/RequestDetails.test.jsx`, `apps/web/src/pages/NewRequest.jsx`, and `apps/web/src/App.jsx` if measurements support a routing change. Reuse the existing Playwright fixture, Vitest harness, and design components.

- [ ] **Cover main intake and draft resumption.** In Chromium, enter a product description or website, generate the ICP from a mocked provider, edit a criterion, save, reload, then launch. Assert that the last saved inputs drive the request and the result screen shows the summary from Task 1. Keep the existing direct-company, suppressed CSV, and workspace-sharing smoke checks.
- [ ] **Stabilize the intake tests.** Make fixture responses explicit. Wait on the expected request, visible heading, or saved-field state. Add a regression for the saved draft loading while the user edits an input, asserting that an older response cannot replace the newer edit.
- [ ] **Verify keyboard and accessible status.** Cover draft navigation, evidence drawer and export dialog with keyboard-only browser assertions for focus, labelled controls, Escape and focus return. Announce run and verification updates via an accessible status region. Test the main page at desktop and phone widths. Record results for a screen-reader pass where that environment is available.
- [ ] **Record a repeatable startup baseline.** Compare the production build's dashboard and request routes with a cold cache and a fixed mobile or slower-device profile. Record the entry chunk and compressed size alongside navigation timing and the largest visible content paint where available. Apply route-level lazy loading only when the baseline shows substantial eager loading from unrelated routes. Compare the same profiles afterward and rerun the main smoke flow.
- [ ] **Run focused tests.** From `apps/web`, run `npm test -- src/pages/NewRequest.test.jsx src/pages/request-details/RequestDetails.test.jsx`, then `npm run build`. From `apps/api`, set `QUARRY_BROWSER_SMOKE=1` and run `python -m pytest tests/browser/test_smoke.py -q`.

**Suggested commit** `test: cover ICP draft resume and keyboard review in Chromium`

## Task 11 — Rehearse restore and clarify external-copy follow-up

**Files** `apps/api/app/ops.py`, `apps/api/app/compliance/person_erasure.py`, `apps/api/app/db/erasure.py`, `apps/web/src/pages/Privacy.jsx`, `apps/api/tests/test_ops.py`, `apps/api/tests/phase2/test_compliance.py`, and [deployment and operations](../../product/05-Deployment-and-Operations.md). Use the existing erasure, suppression, job and audit records.

- [ ] **Write a restore rehearsal.** With a temporary database, snapshot an account that has a matching lead, a pending handoff, and an outreach enrollment. Erase the fixture person, restore the snapshot to a separate database, and reapply the known erasure using the current service before enabling workers. Verify the contact remains erased and suppressed and that pending handoffs cannot deliver the old contact. Exercise the same process with a previously removed account and verify its scheduled work is absent from the resumed queue.
- [ ] **Document the repeatable restore sequence.** Start from an isolated copy with workers stopped. Use the existing backup and database status commands to inspect it. Reapply independently authorized, verified post-snapshot erasures and suppression entries through the normal paths. Recheck pending sends, webhooks and CRM jobs before returning the volume to service. Keep replay evidence in the operator's approved records and keep raw identities out of routine logs.
- [ ] **Explain external handling at the point of erasure.** State the scope of the owner's local records, including how suppression applies to the account. Show the local completion and audit reference. Give operators a checklist for exported files, external CRM copies, and recipient mailboxes, using existing destination or delivery metadata where available. Use dummy data to test the workflow and keep the report limited to records the current actor can see.
- [ ] **Run focused tests.** From `apps/api`, run `python -m pytest tests/test_ops.py tests/phase2/test_compliance.py tests/test_flow_hardening.py -q`. Record the rehearsal before attempting the same sequence on a target host.

**Suggested commit** `test: rehearse post-erasure backup restoration`

## Acceptance that needs live evidence

Use the local tasks to prepare the fixtures, measurements, and runbooks. A production deployment still requires the actual host and its TLS, secrets, egress rules, backups, and operator alerts. Provider performance, CRM writes, SPF/DKIM/DMARC alignment, and unsubscribe delivery need authorized live test accounts. Counsel and applicable provider terms determine use of real prospect data and external-copy obligations. Add Exa, Overture, or a hosted page fetcher to production routing after the corresponding trial shows a quality or cost gain and the data-use terms fit. [Release plan](../../product/08-Roadmap-and-Release-Plan.md)

## Implementation verification

The `feat/quarry-lead-quality` branch contains the local implementation and the updated Markdown and PDF product guides. Run the commands below from the indicated application directories with the repository's development dependencies installed.

| Check | Reproduction |
|---|---|
| Discovery, provider limits, email, outreach, watch, CRM and restore rehearsal | From `apps/api`, run `python -m pytest -q`. |
| Labelled first-party and contact baseline | From `apps/api`, run `python -m pytest tests/test_lead_quality_fixtures.py -q -s`. The synthetic stage fixture accepts one company with matching first-party evidence and one current role, rejects the same-name cross-domain claim and former role, leaves unsupported headcount empty, and makes two mocked model calls. |
| Web regressions | From `apps/web`, run `npm test`, `npm run lint` and `npm run build`. |
| Browser flow and startup profile | Build the web app, set `QUARRY_BROWSER_SMOKE=1` and optionally `QUARRY_BROWSER_STARTUP=1`, then run `python -m pytest tests/browser/test_smoke.py -q -s` from `apps/api`. |

The browser scenario uses synthetic provider responses and a temporary SQLite database. The product QA guide records the baseline and the repeat run after route splitting. Record real search and model counts, time to first accepted company, total duration, decision-maker calls per accepted company, and found versus eligible verified addresses in the authorized provider pilot. The browser scenario covers keyboard interactions and phone-width navigation. A screen-reader pass still needs an assistive-technology environment. [Test strategy and QA](../../product/06-Test-Strategy-and-QA.md)

The final local run passed 582 API tests including Chromium, with one fallback-job test skipped because the regular job system was present. All 433 frontend tests, Ruff, and the production build passed. ESLint reported eight warnings and zero errors. All nine regenerated PDFs have extractable text, document tags, bookmarks, and internal destinations.

## Review focus

| Case | Expected result | Covered by |
|---|---|---|
| An older request with no summary and older rows with URL-only provenance | Existing results display and export. Evidence state stays honest. | Tasks 1 and 6 |
| One company's search page mentions another company with a similar name | Official domain and field evidence determine the match. Unresolved identities go to review. | Tasks 2 and 7 |
| Parallel calls reach the run cap or a job restarts mid-run | Reservations prevent overspend. Accepted rows and the stop reason remain visible. | Task 3 |
| A user edits or erases a contact while verification is in progress | The late result cannot restore outdated or erased contact information. | Tasks 2 and 5 |
| CRM sharing or a contact's sending eligibility changes after scheduling | The delivery path rechecks current authorization and suppression before contacting an external service. | Task 6 |
| A slow watch scan or failed IMAP poll overlaps a scheduled follow-up | Periodic jobs stay independent and affected follow-ups wait for a successful poll and fresh eligibility check. | Task 9 |
| A restore predates a recorded erasure | The operator reapplies the verified erasure and audits pending work before allowing the restored instance to send. | Task 11 |

## Definition of done

- [ ] A failed upstream stage shows a reason, and a successful run with few or zero matches shows the right result state.
- [ ] Accepted companies have verified identity evidence. Later enrichment respects the early qualification decision.
- [ ] Contacts show address source and verification method. Exports and handoffs preserve the same useful context and enforce suppression.
- [ ] Provider call ceilings hold under concurrency and resume. Logs omit provider response bodies and personal credentials.
- [x] All focused suites pass and the production build, full test suite, and Chromium smoke pass on the implementation branch.
- [ ] The labelled fixture report is reproducible. Track pilot targets of at least 95% correct company identities and 90% current-role precision among accepted rows. Live quality claims require the separate measured trial.
- [ ] Draft resume preserves the reviewed criteria. Profile and launch screens distinguish local setup readiness from a successful explicit run.
- [ ] Watch coverage and mailbox freshness are visible. The periodic fixture suite covers slow scan isolation and holds follow-ups when inbound checks are stale.
- [ ] The local restore rehearsal verifies erasure and pending handoffs. The browser baseline and keyboard checks document the reviewed paths.

Run these checks from the respective application directories after the implementation is complete. Build the frontend before running the Chromium suite.

```powershell
# apps/web
npm run lint
npm test
npm run build

# apps/api
& .\.venv\Scripts\python.exe -m ruff check .
$env:QUARRY_BROWSER_SMOKE = '1'
& .\.venv\Scripts\python.exe -m pytest -q
```
