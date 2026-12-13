# Hosted pilot acceptance

Record the release SHA, date, tester, and evidence for each check. Use sandbox accounts, controlled recipients, and approved test records. Store raw results and provider keys outside the repository.

## Quality and discovery

1. Review 100 to 200 company results across the pilot's markets, including false matches, stale roles, and missing addresses. Sample whole runs so rejected or low-quality results remain visible. If evaluating recall, independently label a relevant company set first.
2. Export only the review outcomes to a CSV with columns `company_correct,has_first_party_evidence,named_contact_found,role_current,address_found,address_verified,review_minutes,allocated_provider_cost_usd`. Use yes or no for labels. Allocate the total run cost across its reviewed rows and record whether it came from the invoice or an estimate.
3. Run `uv run --directory apps/api python -m app.pilot_metrics <review-csv>` and record the output alongside the sample boundaries and dates.
4. Run the [paired Serper and Exa trial](superpowers/plans/2026-12-10-quarry-lead-quality.md#paired-discovery-trial-inputs) after confirming account terms and credits. Label each result `accepted`, `rejected`, or `needs_review`, then run `uv run --directory apps/api python -m app.pilot_metrics --discovery <review.csv>` before opening the provider key file. Join the results with the attempt log for empty queries and latency, and use provider credit records for cost per accepted company. Evaluate Overture separately for local candidate coverage and duplicate branches.

## Live workflow

| Check | Evidence to keep |
| --- | --- |
| Serper and each enabled AI provider | Run ID, configured model, accepted company count, cost estimate and measured bill if available |
| Verification | Controlled work address, verification status and timestamp, catch-all classification, and expected failure case |
| HubSpot | Sandbox company and contact IDs from two pushes, with the same IDs on the second push |
| SMTP and IMAP | Delivered message headers showing sender authentication, then a reply, controlled bounce and one-click unsubscribe with the resulting enrollment state |
| Uncertain send | Match the Message-ID against the provider's delivery log. Use the sequence's resolution actions and confirm the audit entry. Recording as sent stops follow-ups so a later review can decide whether further contact is appropriate. |
| Rollout and restore | Healthy test release, failed post-switch check with the previous release recovered, and an isolated off-host restore with later erasures and suppressions reapplied |
| Alerts | Probe the site and run `python -m app.ops status --max-queue-age 300 --check-outreach` in the API container. Verify the operator receives failures, including a failed scheduled backup. |

## Privacy and accessibility

- Set `PRIVACY_CONTACT_EMAIL` to a monitored public mailbox and confirm a test request reaches the operator. The scheduler runs retention daily while enabled. Confirm the first purge and verify its audit trail.
- Have counsel review the notice, legal basis, data-broker applicability, provider terms, and allowed markets. Record who handles rights requests for the hosted copy, exported files, CRM copies, and restored backups.
- Observe five to ten people going from signup to their first reviewed shortlist. Record setup failures, time to first shortlist, and the proportion that launches within 24 hours.
- Check keyboard and screen-reader use for signup, intake, results and the lead drawer. Measure mobile startup with the repository's Chromium startup test and record the build SHA and throttling settings.
