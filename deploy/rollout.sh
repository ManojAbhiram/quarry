#!/usr/bin/env bash
set -euo pipefail
umask 077

bundle=$1
cd /opt/quarry
source "$bundle/prune-images.sh"

exec 9>/run/lock/quarry-cd.lock
flock 9

mapfile -t release < "$bundle/release"
commit=${release[0]}
api_ref=${release[1]}
web_ref=${release[2]}
[[ "$commit" =~ ^[0-9a-f]{40}$ ]]
[[ "$api_ref" =~ ^ghcr\.io/[a-z0-9_.-]+/[a-z0-9_.-]+-api@sha256:[0-9a-f]{64}$ ]]
[[ "$web_ref" =~ ^ghcr\.io/[a-z0-9_.-]+/[a-z0-9_.-]+-web@sha256:[0-9a-f]{64}$ ]]

compose=(docker compose --project-name quarry --project-directory "$PWD")
incoming=("${compose[@]}" -f "$bundle/docker-compose.yml")
if [[ -f compose.override.yaml ]]; then
    incoming+=(-f "$PWD/compose.override.yaml")
fi

"${incoming[@]}" config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
for name in ("api", "web"):
    if services[name].get("image", f"quarry-{name}") not in (f"quarry-{name}", f"quarry-{name}:latest"):
        sys.exit(f"Unexpected Compose image for {name}")
'

curl -fsS --max-time 10 http://127.0.0.1:8080/api/ready
prune_quarry_images

docker pull "$api_ref"
docker pull "$web_ref"
for image in "$api_ref" "$web_ref"; do
    revision=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")
    [[ "$revision" == "$commit" ]]
done

for service in api web; do
    container=$("${compose[@]}" ps --quiet "$service")
    current_image=$(docker inspect --format '{{.Image}}' "$container")
    docker image tag "$current_image" "quarry-$service:rollback"
done

# Keep one private SQLite snapshot and the Compose file from before the rollout.
mkdir -p -m 700 cd-rollback
snapshot="/tmp/quarry-cd-$commit-$$.db"
"${compose[@]}" exec -T api python -m app.ops backup "$snapshot" </dev/null
"${compose[@]}" cp "api:$snapshot" "$bundle/quarry.db"
"${compose[@]}" exec -T api rm -- "$snapshot" </dev/null
install -m 600 "$bundle/quarry.db" cd-rollback/quarry.db
install -m 600 docker-compose.yml cd-rollback/docker-compose.yml
schema_before=$( "${compose[@]}" exec -T api python -m app.ops sql 'SELECT version FROM schema_migrations ORDER BY version' )

recover_release() {
    trap - ERR
    local schema_after
    if "${compose[@]}" stop api \
        && schema_after=$( "${compose[@]}" run --rm --no-deps -T --entrypoint python api -m app.ops sql \
            'SELECT version FROM schema_migrations ORDER BY version' ) && [[ "$schema_after" == "$schema_before" ]]; then
        if install -m 644 cd-rollback/docker-compose.yml .docker-compose.cd.next \
            && mv -f .docker-compose.cd.next docker-compose.yml \
            && docker image tag quarry-api:rollback quarry-api:latest \
            && docker image tag quarry-web:rollback quarry-web:latest \
            && "${compose[@]}" up --detach --wait --wait-timeout 180 --no-build --pull never \
            && "${compose[@]}" exec -T web nginx -s reload </dev/null \
            && curl -fsS --max-time 10 http://127.0.0.1:8080/api/ready; then
            printf 'Previous Quarry release restored.\n' >&2
        else
            printf 'Automatic Quarry rollback failed. Inspect cd-rollback before retrying.\n' >&2
        fi
    else
        printf 'Quarry database schema changed or could not be checked. Use the operator recovery procedure.\n' >&2
    fi
    exit 42
}

trap recover_release ERR
for service in api web; do
    if [[ "$service" == api ]]; then ref=$api_ref; else ref=$web_ref; fi
    docker image tag "$ref" "quarry-$service:cd-$commit"
    docker image tag "$ref" "quarry-$service:latest"
    # Keep the local release tags as the only references added by this rollout.
    docker image rm "$ref" || true
done

install -m 644 "$bundle/docker-compose.yml" .docker-compose.cd.next
mv -f .docker-compose.cd.next docker-compose.yml
"${compose[@]}" up --detach --wait --wait-timeout 180 --no-build --pull never
"${compose[@]}" exec -T web nginx -s reload </dev/null
curl -fsS --retry 5 --retry-all-errors --max-time 15 \
    --resolve quarry.run.place:443:127.0.0.1 https://quarry.run.place/api/ready
trap - ERR
printf '\nProduction is ready at commit %s.\n' "$commit"
prune_quarry_images
