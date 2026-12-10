# Quarry Deployment and Operations

[Documentation index](../README.md)

| | |
|---|---|
| **Document** | How to build, configure, deploy, run, back up, upgrade and troubleshoot Quarry |
| **Document revision** | 1.2 |
| **Last reviewed** | 2026-12-10 |
| **Audience** | Service operators and maintainers |

---

# 1. Runtime topology

Quarry ships as two containers defined in `docker-compose.yml`.

| Container | Image source | Port | Role |
|---|---|---|---|
| `api` | `apps/api/Dockerfile` (multi-stage, Python 3.13 slim, non-root uid 10001) | 8000 | FastAPI, job worker, periodic scheduler |
| `web` | `apps/web/Dockerfile` | 8080 | nginx serving the static React build and proxying `/api` to `api` |

State lives in one named volume, `quarry-data`, mounted at `/data`, holding `quarry.db` (plus the SQLite `-wal` and
`-shm` files). Nothing else is persistent.

**Hard rule: run exactly one API process.** The job queue claim, the periodic scheduler, the rate limiter and the
SQLite write lock are all in-process. Starting a second API instance against the same database causes duplicate sends,
duplicate runs and write contention. The Dockerfile starts uvicorn with a single worker on purpose.

# 2. Prerequisites

| Need | Why |
|---|---|
| Docker and docker compose | Production-like run |
| Each user's personal Serper API key | Search; configured in Account settings after sign-in |
| Each user's AI connection and selected primary model | AI work with any of the six supported providers |
| A domain and a TLS-terminating reverse proxy or load balancer | Cookies are `Secure` over https; nginx here listens on plain HTTP |
| An SMTP account for system email | Password reset and team invites |
| Optional: Google OAuth client, HubSpot app, Hunter/Snov/PDL keys | Google sign-in, CRM, waterfall enrichment |

# 3. Configuration

1. Copy `.env.production.example` to `.env.production`. It documents deployment settings. Real values go
   in a local untracked file or through the hosted environment's secret injection.
2. Set `SECRET_KEY` (generate with `openssl rand -hex 32`). The API refuses to start without it. Search and AI keys are saved per user in Account settings; no operator search/AI key is required or used as a fallback.
3. For a public deployment set:

| Variable | Value |
|---|---|
| `FRONTEND_URL` | Public web URL (https) |
| `PUBLIC_API_URL` | Public API base URL; used in unsubscribe links, so it must be reachable by email recipients |
| `ALLOWED_ORIGINS` | The web origin(s) |
| `COOKIE_SECURE` | `true` |
| `COOKIE_SAMESITE` | `lax` when web and API share a site; `none` (forces Secure) when they are on different sites |
| `OUTREACH_POSTAL_ADDRESS` | Real sender postal address (required for compliant sending) |
| `GOOGLE_REDIRECT_URI` | Registered with Google if Google sign-in is on |

4. If web and API are on different origins, build the web image with
   `--build-arg VITE_API_URL=https://api.example.com/api` and include that exact API origin in the CSP `connect-src`.

**Data key rotation.** In the deployment secret manager, store `SECRET_KEY` separately from `DATA_ENCRYPTION_KEYS`, a JSON object from version IDs to Fernet keys. Set `DATA_ENCRYPTION_ACTIVE_KEY` to the version used for new credentials. To rotate, add a new key, set it active and restart. Keep older versions until the corresponding credentials and recoverable backups have been migrated or expired. For an instance with unversioned credentials, retain their original Fernet key in `DATA_ENCRYPTION_LEGACY_KEY` before rotating `SECRET_KEY`. The original Fernet key is the URL-safe Base64 encoding of the SHA-256 digest of the original signing secret. Test an existing credential after rotation.

Keep `SECRET_KEY` stable for ordinary data-key rotation. Rotating it also invalidates existing sessions and links signed with the previous secret, including opt-out, unsubscribe and tracking links.

# 4. Local container run

```bash
cp .env.production.example .env.production      # configure SECRET_KEY and service URLs
docker compose up --build -d
curl http://localhost:8000/api/health            # expect 200
# Open http://localhost:8080 in your browser; the web app proxies /api
```

On first start the API creates the database, applies schema migrations, registers job handlers, starts the worker and
scheduler, and marks orphaned `Pending` requests as failed (except those with a queued job).

After signing in, configure the account's personal Serper key and AI connection before research. Save the provider key, then select models from the OpenRouter catalogue or enter model IDs for the other five providers. Saving keys makes no provider call. See [Personal API Connections](../user-api-connections.md).

Point the host's TLS proxy at `127.0.0.1:8080` and send `Strict-Transport-Security` on HTTPS responses. Compose binds both ports to loopback. The bundled nginx supplies the application security headers and access logs request paths without query strings.

Configure `FORWARDED_ALLOW_IPS` with the actual trusted proxy addresses on the API's network. Have the public edge replace client-supplied forwarded headers. Verify that the API sees distinct client addresses through the deployed proxy chain so auth rate limits apply per client.

## 4.1 Releases on the Oracle Cloud VM

Run `make deploy` from the repository root **on the VM** with Git, GNU Make, Docker Compose and curl installed. The target requires a clean `main` checkout and fetches `origin/main` to confirm that the commit is published. `make deploy-check` runs this verification independently. The deployment uses the `quarry` Compose project, builds one service at a time, waits for both services to become healthy, and checks `/api/ready` through the local web proxy.

For the first release after the archive-based installation, prepare a checkout beside `/opt/quarry`. Carry over the host's production environment and proxy files so the new checkout uses the existing signing keys and HTTPS setup.

```bash
sudo apt-get install -y make
sudo git clone --branch main --single-branch https://github.com/ManojAbhiram/quarry.git /opt/quarry-main
sudo install -m 600 /opt/quarry/.env.production /opt/quarry-main/.env.production
sudo install -m 644 /opt/quarry/compose.override.yaml /opt/quarry-main/compose.override.yaml
sudo install -m 644 /opt/quarry/nginx.oci.conf /opt/quarry-main/nginx.oci.conf
```

For each release, back up the existing SQLite database using [the backup procedure](#7-backup-and-restore). Run its Compose commands with `docker compose --project-name quarry` so they address the live stack. Then update the checkout and deploy.

```bash
cd /opt/quarry-main
sudo git pull --ff-only origin main
sudo make deploy
```

The `quarry` project name reuses the existing `quarry_quarry-data` Docker volume. Check the public `/api/ready` URL after each release to confirm the HTTPS proxy can reach the app.

# 5. Local development

```bash
# API (http://localhost:8000, Swagger at /docs)
cd apps/api && cp .env.example .env && uv sync
uv run uvicorn app.main:app --reload

# Web (http://localhost:3000, proxies /api)
cd apps/web && npm install && npm run dev
```

The dev web server also serves a component showcase at `/ui-lab`. Do not run `--reload` with a real queue of jobs you
care about; a hot reload restarts the worker.

# 6. Schema migrations

* Migrations run automatically at API startup, before the app serves requests, in one transaction. A failure rolls
  back and the API does not start.
* Versions are recorded in `schema_migrations`. Version 1 is the baseline.
* To change the schema, append a migration with the next consecutive version in `app/db/migrations.py`; never edit or
  reorder a released one. Add a test beside `tests/db/test_migrations.py`.
* Startup logs a `Schema drift` warning if a model column is missing in the database, meaning a migration was
  forgotten.

**Before upgrading a database that holds real data, back up the volume.**

# 7. Backup and restore

SQLite in WAL mode is safe to copy only with the right method.

| Method | Command | Notes |
|---|---|---|
| Online backup | `docker compose exec -T api python -m app.ops backup /data/quarry-YYYY-MM-DD.db` then copy the snapshot out using `docker compose cp` | Captures committed WAL data and verifies SQLite integrity. Each backup requires a new filename |
| Cold copy | `docker compose stop api`, copy the volume contents including `-wal` and `-shm`, `docker compose start api` | Simple, short downtime |

**Restore.** Stop `api`, replace `/data/quarry.db` (remove stale `-wal` and `-shm`), start `api`. Test a restore at
least once before relying on backups.

**Schedule.** Configure a daily host job that creates a dated snapshot and copies it to encrypted storage outside the volume. Set the backup retention policy and have the scheduler report failures. Rehearse restoration on a separate volume and reapply erasures recorded after the snapshot date.

## Restore and replay rehearsal

Restore to a separate SQLite volume with jobs, outreach, webhook delivery and watches stopped. Inspect the database with the operator status command. Reapply verified post-snapshot erasures and suppressions using the normal application paths, then inspect pending work before allowing workers to start. The local restore test covers a person's pending delivery and enrollment and a removed account's queued job.

Research ceilings can be configured with `MAX_LEADS_TO_PROCESS`, `MAX_SEARCH_CALLS_PER_RUN`, `MAX_LLM_CALLS_PER_RUN`, `MAX_ESTIMATED_INPUT_TOKENS_PER_RUN`, and `MAX_RUN_SECONDS`. Optional `MAX_MONTHLY_SEARCH_CALLS_PER_USER` and `MAX_MONTHLY_LLM_CALLS_PER_USER` default to zero for unlimited monthly calls. The per-run limits apply independently.

# 8. Scheduled work

| Work | Cadence | Mechanism |
|---|---|---|
| Send due outreach steps | Every minute | In-process scheduler enqueues `outreach.send_due` |
| Poll mailboxes for replies and bounces | Every 5 minutes | `outreach.poll_replies` |
| Deliver and retry webhooks | Every minute | `webhooks.deliver` |
| Signal scan, saved-search alerts | Every 6 hours | `signals.scan`, `searches.run` |
| Retention purge | Run daily | `python -m app.compliance.retention [--days 30] [--dry-run]` or `POST /api/compliance/retention/run`; schedule it with host cron |
| Expired session cleanup | At startup | `connect_db()` |

Set `P3_SCHEDULER=false` to stop the periodic loop (for example during maintenance).

# 9. Monitoring

| Signal | How to check |
|---|---|
| Liveness | `GET /api/health`; the container HEALTHCHECK calls it every 30 s |
| Readiness | `GET /api/ready` verifies the database can be read |
| Job health | `docker compose exec -T api python -m app.ops status --max-queue-age 300` reports queue depth, recent failures and due-job age. It exits nonzero if a job has been due for over five minutes |
| Run outcomes | Request `status` and `failure_reason` in the app |
| Spend | Operator status reports estimated spend, Serper calls and AI calls for the past 24 hours. `GET /api/usage/summary` gives the requesting account's usage |
| Mailbox health | Mailbox `paused` and `pause_reason`; bounce rate in sequence stats |
| Webhook health | Delivery log per webhook |
| Logs | `docker compose logs -f api web`; nginx access logs include request duration and HTTP status |

Before hosting, attach an uptime monitor to `/api/ready` and route nonzero queue checks to the operator. Collect proxy latency and 5xx rates, daily provider usage and volume free space using the host's monitoring stack.

# 10. Capacity and limits

| Limit | Value | Action when reached |
|---|---|---|
| API processes | 1 | Move to Postgres before adding more |
| Concurrent jobs | `JOB_WORKER_CONCURRENCY` (4) | Raise cautiously; writes still serialize |
| Active runs per account | `MAX_ACTIVE_RUNS_PER_USER` (3) | Wait for a run to finish or cancel it |
| Scraper HTTP body per response | `MAX_SCRAPE_RESPONSE_BYTES` (2 MiB) | Oversized pages are skipped |
| `num_leads` per request | 200 | Hard validation |
| Mailbox daily cap | 40 default | Per mailbox setting |
| Disk | The volume | Monitor; SQLite grows with leads and the search cache |

# 11. Runbooks

## 11.1 The API will not start

| Symptom in logs | Cause | Fix |
|---|---|---|
| Missing `SECRET_KEY` | Environment not loaded | Check `.env.production` and the compose `env_file` |
| Migration error | A migration failed and rolled back | Restore the backup, fix the migration, redeploy |
| `Schema drift` warning | Model column missing in DB | Add the migration |
| Database is locked | A second process is using the file | Ensure one API container; stop any stray process |

## 11.2 Runs stay Pending

1. `GET /api/jobs?kind=pipeline.run`: is the job `queued`, `running` or `failed`?
2. `queued` for a long time: worker not running or concurrency saturated; check logs for handler errors.
3. `failed`: read the job `error`; common causes are invalid or exhausted personal Serper credentials (401, 403, 429), or a missing/disconnected AI connection or model. Have the job owner review Account settings; changing operator environment keys will not repair a personal connection.
4. After a restart, `running` jobs are re-queued automatically; a resumed run repeats work from the start.

## 11.3 Leads show "Enrichment failed"

The LLM call failed or returned unparsable output. The lead is kept with a reason. Check the owner's saved AI connection, selected model, provider access, and rate limits, then use Retry on the lead (queues `lead.retry_enrichment`).

## 11.4 A mailbox stopped sending

1. Look for `paused` with a `pause_reason`. A hard-bounce rate above 2% after 20 sends pauses it.
2. Fix the cause (clean the list, check SPF, DKIM and DMARC with the DNS preflight), then Resume.
3. If not paused: confirm the send window, daily cap or warmup ramp is not the limit, and that the contacts are not
   suppressed.
4. Use "Test connection" to confirm SMTP and IMAP credentials.

## 11.5 Handle an opt-out or erasure request

1. Add the address or domain under Compliance, Suppressions (or the recipient uses the public opt-out link).
2. For erasure, use the Compliance erase tool with the person's email; confirm the audit entry.
3. Remember backups: restore procedures must re-apply erasures made since the backup.

# 12. Release procedure

1. All checks green: `uv run ruff check .`, `uv run pytest`, `npm run lint`, `npx vitest run`, `npm run build`
   (CI runs the same).
2. Back up the volume.
3. `docker compose up --build -d`.
4. Check `/api/health`, log in, open a recent request, and confirm the job list is healthy.
5. Roll back by redeploying the previous image and restoring the backup if a migration ran.

Password reset links issued before the single-use version was deployed must be requested again.

# 13. Pre-hosting checklist

* [ ] Legal review complete; privacy notice and terms published (see document 04)
* [ ] `OUTREACH_POSTAL_ADDRESS` set
* [ ] TLS in front; HSTS and security headers added at the proxy
* [ ] Versioned data-encryption key and a secret manager for `SECRET_KEY`
* [ ] Backups scheduled and a restore tested
* [ ] Retention purge scheduled
* [ ] Monitoring and uptime checks in place
* [ ] Test account setup, including encrypted keys, OpenRouter discovery, manual model entry, and the new-account introduction
* [ ] End-to-end run with real keys: pipeline, verification providers, SMTP and IMAP, HubSpot
* [x] Two-account Chromium check of shared lists and requests in one workspace
* [x] Dependency and secret scanning configured in CI
