# Quarry Roadmap and Release Plan

[Documentation index](../README.md)

| | |
|---|---|
| **Document** | What is done, what remains, and the order to do it in |
| **Document revision** | 1.2 |
| **Last reviewed** | 2026-12-10 |

---

# 1. Where the product stands

The foundation, data trust, outreach, and growth modules are implemented, with known limits documented in the product requirements. Quarry now has the whole loop: discover, enrich, verify, score, watch, send, sync and
comply. Security controls include an SSRF guard with DNS pinning and coverage across outbound fetchers, including MX checks.

Personal API connections and a six-stop new-account introduction are also implemented. OpenRouter supports anonymous model discovery. The other five AI providers support manual model entry. Saving credentials and progressing through the tour never trigger search or generation.

Validation remains incomplete: customer interviews and extraction accuracy measurements are pending. Automated coverage of live-service paths uses mocks. The
remaining work is therefore mostly verification, legal review and validation, not new features.

The launch hardening includes single-use password resets, session revocation, versioned data encryption, per-account run admission, bounded scraper responses, proxy headers and CI security scans. The local Chromium flow covers onboarding, account connections, request results, CSV export and two-account sharing. The backup and operator status commands are ready for deployment scheduling.

# 2. Delivery status by phase

| Phase | Scope | Status |
|---|---|---|
| **1 Foundation** | Durable job queue with retry, cancel and recovery; LLM failures made visible; CI and tests; cookie sessions and CSRF; migrations | Done |
| **2 Data trust and compliance** | Four-state email status with dates; pluggable verifier; provenance; provider usage estimates and sample run; suppression ledger, opt-out, erasure, audit log, retention, region flag | Done |
| **3 Features** | Outreach (SMTP and IMAP, sequences, caps, warmup, auto-pause, unsubscribe, DNS preflight); webhooks, API keys; signals and saved-search alerts; waterfall enrichment; batch AI scoring | Done |
| **4 Growth** | Organizations and roles, sharing, usage reporting, HubSpot, background CRM pushes | Done |
| **Personal connections and introduction** | Account-owned encrypted Serper/AI credentials, direct adapters, primary/fast models, owner-scoped background work, six-stop introduction | Implemented for all six supported providers |
| **Hardening** | Outbound address guards, response-size limits, active run caps, single-use resets and session revocation, versioned data encryption, mailbox connection checks, asynchronous invites, toasts and sticky dialog actions | Implemented |
| **Release checks** | Chromium smoke tests, two-account sharing, core contrast checks, dependency audits, secret scanning, backup and readiness tooling | Implemented or configured in CI. Hosted rollout and live-service acceptance remain open |

## Lead quality implementation

The application has first-party evidence and required company filters, durable provider budgets, explicit bounded samples, actionable result summaries, selected-contact verification, current-permission CRM checks, independent watch scheduling, and a local post-erasure restore rehearsal. Live provider comparisons, real mailbox and CRM acceptance, and deployment on a target host remain release work.

# 3. Open work

## 3.1 Must do before a hosted launch

| # | Item | Why | Effort |
|---|---|---|---|
| 1 | Legal review: data-broker status, legitimate-interest assessment, DPA, subprocessor list, terms and privacy notice | The largest unresolved risk; third-party personal data | External |
| 2 | Live-service verification of personal AI/Serper connections and integrations: full pipeline with a real Serper key; email verification providers; real SMTP and IMAP; HubSpot; cost estimate and sample run | Automated coverage uses mocked transports; public-catalogue reachability does not validate inference or account access | M |
| 4 | Provision the secret manager and verify signing and data key rotation on the host | Rotation support is implemented | M |
| 5 | Configure public TLS and HSTS and verify the served security headers | Bundled nginx sets application headers | S |
| 6 | Connect hosted uptime, error, queue and spend monitoring to operator paging | Readiness, queue status and logs are available | M |
| 7 | Schedule backups and retention purge, then restore a snapshot on the target host | A temporary SQLite restore has automated coverage | S |

## 3.2 Should do soon

| # | Item | Notes |
|---|---|---|
| 8 | Customer discovery: 5 to 10 conversations with list builders; optional concierge pilot | Validate the user profile and initial research niche |
| 9 | Measure accuracy: labelled set of 100 to 200 leads; track bounce and reply | Backs the "data trust" claim |
| 10 | Measure run time and provider usage | Replace estimates |
| 12 | Formal screen-reader review and a full-page accessibility pass | Core contrast and keyboard checks run automatically |
| 22 | Review protected model metadata and verification billing policies | Enable additional provider setup only with recorded billing evidence or an explicit policy decision |

## 3.3 Later

| # | Item | Trigger |
|---|---|---|
| 16 | Postgres, multi-worker queue (`FOR UPDATE SKIP LOCKED`), shared rate limiter | More than one instance, or throughput limits |
| 17 | Pipeline checkpoints so a crash does not repeat spend | Cost complaints after restarts |
| 18 | Gmail and Microsoft OAuth mailboxes | Demand outweighs the security-assessment cost |
| 19 | More CRMs (Salesforce, Pipedrive), Zapier and Make, browser extension | Customer pull |
| 20 | Playwright network isolation or DNS pinning | If Playwright is enabled in production |
| 21 | Metrics and tracing platform | Growth |

# 4. Recommended sequence

```mermaid title="Sequence to launch" page=portrait
flowchart LR
  A[Verify hosted TLS<br/>and application headers] --> B[Live-service<br/>verification]
  B --> C[Measure accuracy,<br/>time and cost]
  C --> D[Customer<br/>conversations]
  D --> E[Legal review<br/>and notices]
  E --> F[Monitoring, backups,<br/>key management]
  F --> G[Hosted launch<br/>to a small cohort]
  G --> H[Scale: Postgres,<br/>more integrations]
```

Items A to C are engineering and can start now. D and E depend on other people and have the longest lead time, so
start them in parallel.

# 5. Launch criteria

A hosted launch to external users is allowed when all of these are true:

1. Legal review is complete and the privacy notice, terms and postal address are published and configured.
2. Each live integration has passed one recorded end-to-end run.
3. Backups run on a schedule and a restore has been tested.
4. Monitoring pages the operator on downtime or a stuck queue.
5. The pre-hosting checklist in document 05 is fully ticked.
6. At least one real list has been delivered and its bounce rate recorded.

# 6. Success measures after launch

| Measure | Target to calibrate |
|---|---|
| Activation: launch a run within 24 hours of sign-up | Baseline first |
| Time to first result | Under 10 minutes for 25 leads |
| Hard bounce on Verified and Likely emails | Under 2% |
| Runs Completed | Over 95% |
| Enrichment failure rate | Under 5% |
| Honoured opt-outs | 100% |

# 7. Decision rule

If, after real users receive real lists, none will introduce a colleague or send the list in a live campaign
within a few weeks, the niche or the thesis is wrong. Revisit the premise before writing more features.

# 8. Document index

| # | Document | Contents |
|---|---|---|
| 01 | [Product Requirements](01-PRD.md) | Problem, goals, personas, functional requirements, metrics, risks |
| 02 | [System Design](02-System-Design.md) | Architecture, flows, data and security architecture, decisions, scaling |
| 03 | [Data Model and API](03-Data-Model-and-API.md) | Tables, modules, scoring and outreach rules, endpoint catalogue, configuration |
| 04 | [Security and Compliance](04-Security-and-Compliance.md) | Threat model, controls, privacy design, legal map, known gaps |
| 05 | [Deployment and Operations](05-Deployment-and-Operations.md) | Topology, configuration, backups, runbooks, checklist |
| 06 | [Test Strategy and QA](06-Test-Strategy-and-QA.md) | Test pyramid, regression coverage, gaps, release gate |
| 07 | [UX and Design Spec](07-UX-and-Design-Spec.md) | Information architecture, screens, visual system, accessibility |
| 08 | Roadmap and Release Plan | This document |
| 09 | [Customer Guide](09-Product-Guide.md) | Account setup, research, review, outreach, integrations, and troubleshooting |

See the [documentation index](../README.md) for connection policies and PDF editions.
