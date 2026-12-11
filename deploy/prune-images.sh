# Source from the production deployment script. Only the CD release tags are eligible.

quarry_docker_usage() {
    local docker_root
    docker_root=$(docker info --format '{{.DockerRootDir}}') || return 1
    df -P "$docker_root" | awk 'NR == 2 { sub(/%$/, "", $5); print $5 }'
}

prune_quarry_images() {
    local usage images protected container image tag
    usage=$(quarry_docker_usage) || return 1
    [[ "$usage" =~ ^[0-9]+$ ]] || return 1
    if (( usage < 85 )); then
        printf 'Docker disk usage is %s%%. Skipping image cleanup.\n' "$usage"
        return 0
    fi

    protected=$(docker image inspect --format '{{.Id}}' \
        quarry-api:latest quarry-web:latest quarry-api:rollback quarry-web:rollback 2>/dev/null || true)
    images=$(docker image ls --format '{{.Repository}}:{{.Tag}}' | tac) || return 1

    while IFS= read -r tag; do
        [[ "$tag" =~ ^quarry-(api|web):cd-[0-9a-f]{40}$ ]] || continue
        image=$(docker image inspect --format '{{.Id}}' "$tag") || continue
        if grep -Fxq "$image" <<<"$protected"; then
            continue
        fi
        container=$(docker ps -aq --filter "ancestor=$image") || return 1
        [[ -z "$container" ]] || continue
        if docker image rm "$tag"; then
            usage=$(quarry_docker_usage) || return 1
            [[ "$usage" =~ ^[0-9]+$ ]] || return 1
            if (( usage < 85 )); then
                return 0
            fi
        fi
    done <<<"$images"

    printf 'Docker disk usage remains at %s%% after checking old Quarry images.\n' "$usage"
}
