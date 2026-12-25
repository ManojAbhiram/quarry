# Quarry production runbook

Quarry runs on an Oracle Cloud VM as the `quarry` Docker Compose project. The VM
can pull published images or build from GitHub's `main` branch. The web container serves
the UI and proxies `/api` to the API. SQLite is on the `quarry_quarry-data` volume.

For the Hyderabad Ampere migration, see the [Quarry Resource Manager stack](../deploy/oci/README.md).
The replacement Micro runs x86-64 on the original production disk. It has
1 GB of RAM and 4 GiB of swap. The Arm host needs a compatible Ubuntu image
and native containers.

## 1. Connect to the production VM

Set the SSH destination on your workstation in `%USERPROFILE%\.ssh\config`
(Windows) or `~/.ssh/config` (Linux, macOS, or WSL). Create the file if needed.
Replace the IP and key path with the OCI instance's public IP and the private key
you already use to connect. Use `ubuntu` for Ubuntu or `opc` for Oracle Linux.
Quote the key path if it contains spaces. [OCI SSH guide](https://docs.oracle.com/en-us/iaas/Content/Compute/Tasks/connect-to-linux-instance.htm)

```ssh-config
Host quarry-prod
    HostName YOUR_VM_PUBLIC_IP
    User ubuntu
    IdentityFile ~/.ssh/YOUR_OCI_PRIVATE_KEY
    IdentitiesOnly yes
```

Run Make from the repository root. On Windows use Git Bash with GNU Make on
`PATH`, or WSL with its own Make and SSH config.

```bash
ssh -G quarry-prod        # Show the resolved host, user and identity file
make ssh-root            # Runs ssh -t quarry-prod sudo -i
```

If you already use an SSH alias, pass it with `make ssh-root SSH_HOST=my-alias`.
Once connected, `whoami` should show `root`. Run `cd /opt/quarry-main` for the
production checkout.

## 2. Publish, build, and roll out

### Publish code from your workstation

Stage your changed files, commit, and push your branch. Merge the PR into
`main`. After CI passes for a push to `main`, CD builds and publishes the API
and web images to GitHub Container Registry with the full commit SHA as the tag.
The dual-platform workflow smoke-tests each service on native AMD64 and Arm64
runners. Before using a release on Ampere, confirm both images list `linux/arm64`.
Older releases can be AMD64-only.

```bash
for service in api web; do
  docker buildx imagetools inspect "ghcr.io/manojabhiram/quarry-$service:$(git rev-parse origin/main)"
done
```

### Enable automatic rollout to OCI

On the production VM, install the poller and its systemd units from a trusted
Quarry checkout. The timer uses outbound HTTPS to GitHub and GHCR. GitHub
Actions publishes the images, and the VM deploys once it sees a successful
publication for the current `main` commit. It pulls the public Quarry images
by digest and checks each image's source commit.

```bash
sudo install -D -m 644 deploy/pull-release.py /usr/local/lib/quarry-cd/pull-release.py
sudo install -m 644 deploy/quarry-cd.service deploy/quarry-cd.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now quarry-cd.timer
sudo systemctl start quarry-cd.service
journalctl -u quarry-cd.service -n 100 --no-pager
```

The service checks for updates about every four minutes. It uses the existing
Compose installation in `/opt/quarry`, keeps the VM's environment and proxy
override, takes a SQLite snapshot, and verifies
`https://quarry.run.place/api/ready`. The previous API and web images keep
local `:rollback` tags. The preceding Compose file and database snapshot are
in `/opt/quarry/cd-rollback/`. A failed rollout is visible in the service log.
If the deployment fails after switching releases, the service stops the API and checks the migration ledger. When the ledger matches the previous release, it restores the previous Compose file and images. The database snapshot is available for a manual recovery if the schema changed. A failed release is blocked in `/var/lib/quarry-cd/failed` so the timer does not repeatedly activate it. After diagnosing the failure, ship a new commit or clear the marker to retry the same commit explicitly.

The deployment measures the filesystem holding Docker's data. At **85% disk
usage or higher**, it removes old Quarry CD image tags until usage falls
below 85% or there are no eligible images. It preserves the active and
rollback images and skips anything referenced by a container. RAM usage
does not trigger disk cleanup. Cleanup is limited to images on the VM.

For environment-only edits on this installation, edit
`/opt/quarry/.env.production` on the VM and apply it to the installed API
image. Run this outside an active CD rollout.

```bash
cd /opt/quarry
sudoedit .env.production
sudo docker compose --project-name quarry up -d --wait --no-build --pull never --no-deps api
sudo docker compose --project-name quarry exec -T web nginx -s reload
curl -fsS https://quarry.run.place/api/ready
```

### Push a change

```bash
git status --short
git add -p
git commit -m "Describe the Quarry change"
git push -u origin HEAD
```

`git add -p` stages tracked edits. Stage any new source files explicitly before
committing.

### Build and release manually from a Git checkout

```bash
cd /opt/quarry-main
git switch main
git pull --ff-only origin main
make deploy-check
```

Run one release at a time and complete each row's build and rollout in order.
Back up SQLite before a release
that can migrate the database. [Online backup procedure](product/05-Deployment-and-Operations.md#7-backup-and-restore)

| Change | Build on the VM | Roll out on the VM |
|---|---|---|
| API only | `make build-api` | `make rollout-api` |
| Web only | `make build-web` | `make rollout-web` |
| API and web, or shared Compose changes | `make build` | `make rollout` |
| API code and runtime environment | Edit `.env.production`, then `make build-api` | `make rollout-api` |
| API runtime environment only | Edit `.env.production` | `make rollout-env` |
| Web build-time settings only | Update web build arguments, then `make build-web` | `make rollout-web` |

Run `make deploy` for the first start or to build and roll out the whole stack
in one command. The release targets verify a clean checkout of published
`main` and validate Compose. Rollout targets wait for the services and check
`/api/ready` through the web container. After an API rollout the web proxy
reloads its upstream address inside the existing web container.

```bash
docker compose --project-name quarry ps
docker compose --project-name quarry logs --tail=100 api web
curl -fsS https://quarry.example.com/api/ready
```

Use the actual public URL in the final check. Keep the project name `quarry`
so Compose uses the existing production volume.

### First release from the Git checkout

If the VM still runs from the older archive in `/opt/quarry`, make a backup
first. With Git, GNU Make, Docker Compose and curl installed, create the
checkout once, then carry over the host's existing env and proxy settings.

```bash
git clone --branch main --single-branch https://github.com/ManojAbhiram/quarry.git /opt/quarry-main
cd /opt/quarry-main
install -m 600 /opt/quarry/.env.production .env.production
# Copy these only if the archive deployment has them.
test ! -f /opt/quarry/compose.override.yaml || cp /opt/quarry/compose.override.yaml .
test ! -f /opt/quarry/nginx.oci.conf || cp /opt/quarry/nginx.oci.conf .
make deploy
```

If the override references a certificate, use its existing location or carry
it over before running `make deploy`.

## 3. Edit production environment variables

| File | Where it is used |
|---|---|
| `apps/api/.env` | Local API development |
| `.env.production` | API container, beside `docker-compose.yml` on the VM. A workstation copy is used by local Compose |
| `apps/api/.env.example` and `.env.production.example` | Tracked templates with placeholders |

The real files are Git-ignored. To create a missing production file on an
existing installation, recover the original from the previous checkout or
your secret backup. For a brand-new installation only, copy the template and
set a fresh `SECRET_KEY` generated with `openssl rand -hex 32`. Keep an existing
`SECRET_KEY` and the existing `DATA_ENCRYPTION_*` values when changing unrelated
settings so sessions and stored credentials stay usable.

```bash
# New installation only, from /opt/quarry-main
test -e .env.production || install -m 600 .env.production.example .env.production
```

```bash
# Routine edits on the VM
cd /opt/quarry-main
chmod 600 .env.production
nano .env.production
make env-prod
make rollout-env
```

`make env-local` and `make env-prod` display the existing variable names with
every value masked. The actual files keep the values required by the running
application. Assign each key once. Use single quotes for a literal value
containing a dollar sign so Compose preserves it. Compose reads the API
environment when it creates the container, so use `make rollout-env` after an
edit. If an API build is already pending, use `make rollout-api` to apply that
build and the env change together. [Docker Compose environment files](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables)

Compose sets the production `DATABASE_URL` to the SQLite file on the mounted
volume. The connection path comes from `docker-compose.yml`.

`VITE_API_URL` is a public build-time argument. The usual same-origin setup
uses `/api` and needs no web setting when the domain changes. If you deliberately
serve the API at a separate origin, set `services.web.build.args.VITE_API_URL`
in the host's Compose override, update the web CSP `connect-src` and API
CORS/cookie settings, then build and roll out the affected services. Keep
credentials in the API environment.

## 4. Point a domain at the VM

1. At your DNS provider, add an **A** record for the host you want, such as
   `quarry.example.com`, with the VM's public IPv4 address as its value. Use a
   reserved OCI public IP if you need the address to stay assigned across VM
   replacements. [OCI public IPs](https://docs.oracle.com/en-us/iaas/Content/Network/Tasks/managingpublicIPs.htm)
2. Allow inbound TCP 80 and 443 in the OCI security list or network security
   group and the VM firewall. Keep the Compose app ports on loopback.
   [OCI network rules](https://docs.oracle.com/en-us/iaas/Content/Security/Reference/configuration_tasks.htm)
3. Check public resolution with `nslookup quarry.example.com`. Configure the
   existing edge proxy to serve that hostname over HTTPS and forward requests
   to `http://127.0.0.1:8080` if the proxy runs on the host. On the VM, use
   `ss -ltnp` and `docker compose --project-name quarry ps` to find the current
   listener. If the OCI Compose override runs the proxy, edit its
   `nginx.oci.conf` and certificate mounts and keep its existing internal
   upstream. For host-managed nginx, set the new `server_name`, run
   `nginx -t`, reload nginx, then run `certbot --nginx -d quarry.example.com`
   with the nginx plugin installed. [Certbot for nginx](https://certbot.eff.org/instructions?os=snap&ws=nginx)
4. Verify `curl -fsS https://quarry.example.com/api/ready`, then update
   `.env.production` and run `make rollout-env`.

```dotenv
FRONTEND_URL=https://quarry.example.com
PUBLIC_API_URL=https://quarry.example.com
ALLOWED_ORIGINS=https://quarry.example.com
COOKIE_SECURE=true
COOKIE_SAMESITE=lax
COOKIE_DOMAIN=
```

Keep the trusted proxy settings appropriate to the actual proxy chain. After
cutover, sign in through the domain to get cookies for that hostname, and
check reset and invite links. [Proxy and forwarded headers](product/05-Deployment-and-Operations.md#4-local-container-run)

## 5. Enable system SMTP

Set these keys in the VM's `.env.production`. Use the values already working
in `apps/api/.env` to reuse the local mailbox, or use a dedicated production
sender. For Gmail, use the full email address and an App Password generated
with 2-Step Verification. Quarry uses STARTTLS on 587 and implicit TLS on 465.
[Google App Passwords](https://support.google.com/mail/answer/185833) · [Gmail SMTP](https://developers.google.com/workspace/gmail/imap/imap-smtp)

```dotenv
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=sender@example.com
SMTP_PASSWORD='REPLACE_WITH_APP_PASSWORD'
SMTP_FROM="Quarry <sender@example.com>"
```

Apply with `make rollout-env`. From the public site, request a password reset
for an existing password-based account you control. Confirm that the email
arrives and that its link uses the public URL. Quarry also uses this SMTP
configuration for team invitations.

The public product suggestion form sends to `SUGGESTIONS_ADMIN_EMAIL`. Leave
it blank to use `SMTP_USERNAME` when that setting is an email address. The
visitor's email goes into `Reply-To` so the admin can reply directly.

For timeouts, check outbound connectivity from the API container. Use port
587 or 465 for Gmail. OCI blocks outbound port 25 by default on newer
tenancies. An authentication failure points to the SMTP username, App Password,
or provider policy. [OCI SMTP restriction](https://docs.oracle.com/en-us/iaas/releasenotes/changes/f7e95770-9844-43db-916c-6ccbaf2cfe24/index.htm)

```bash
docker compose --project-name quarry exec -T api python -c 'from app.core.config import settings; import socket; print(socket.create_connection((settings.SMTP_HOST, settings.SMTP_PORT), timeout=10).getpeername())'
docker compose --project-name quarry logs --tail=100 api
```

## 6. Enable Google sign-in

Google's web OAuth redirect requires an HTTPS hostname. A raw public IP is
rejected even if it serves HTTPS, so complete the DNS and TLS setup first.
[Google redirect URI rules](https://developers.google.com/identity/protocols/oauth2/web-server#uri-validation)

1. In **Google Cloud → Google Auth Platform**, configure Branding and
   Audience. Add your account as a test user while an External app is in
   Testing, or publish the app when ready to allow your intended users.
2. Under **Clients**, select or create a **Web application** client. Add
   `https://quarry.example.com/api/auth/google/callback` under **Authorized
   redirect URIs**. If reusing the local client, keep its localhost callback
   registered as an additional URI.
3. Set the matching client credentials and callback in the VM's
   `.env.production`. Google matches the scheme, host, path, and trailing
   slash exactly. [Google web-server OAuth setup](https://developers.google.com/identity/protocols/oauth2/web-server)

```dotenv
GOOGLE_CLIENT_ID=REPLACE_WITH_WEB_CLIENT_ID
GOOGLE_CLIENT_SECRET='REPLACE_WITH_WEB_CLIENT_SECRET'
GOOGLE_REDIRECT_URI=https://quarry.example.com/api/auth/google/callback
```

Run `make rollout-env`, then open the HTTPS site in a private browser window
and complete **Continue with Google**. The public API callback exchanges the
code and redirects the browser to the web app using `FRONTEND_URL`.

## 7. Test and access SQLite

Run local targets from the workstation checkout and production targets from
`/opt/quarry-main` on the VM. Build and roll out the API once with this
runbook's release before using its production database commands.

| Task | Local | Production |
|---|---|---|
| Database tests using temporary databases | `make db-test-local` | Run the test suite on the workstation or in CI |
| Check SQLite integrity and migration table | `make db-check-local` | `make db-check-prod` |
| Open read-only SQLite through a Python console | `make db-shell-local` | `make db-shell-prod` |

Local checks and access use the API's `DATABASE_URL`, which defaults to
`apps/api/quarry.db` when run from the API directory. Start the API once to
create and migrate a new database. Production uses `/data/quarry.db` in the API
container. In either database console:

```python
db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
exit()
```

For a quick check of the deployed API's database connection, use the public
`/api/ready` endpoint as well as the direct SQLite check above.
