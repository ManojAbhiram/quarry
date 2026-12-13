"""Deploy the current main commit after its GitHub CD publication succeeds."""

import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlencode
from urllib.request import Request, urlopen


REPO = "ManojAbhiram/quarry"
API = f"https://api.github.com/repos/{REPO}"
REGISTRY = "https://ghcr.io"
STATE = Path("/var/lib/quarry-cd")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def open_url(url, **headers):
    return urlopen(Request(url, headers=headers), timeout=20)


def github(path):
    with open_url(API + path, Accept="application/vnd.github+json") as response:
        return json.load(response)


def current_release():
    commit = github("/git/ref/heads/main")["object"]["sha"]
    if not SHA.fullmatch(commit):
        raise ValueError("Unexpected main commit SHA")
    if any(marker.exists() and marker.read_text().strip() == commit
           for marker in (STATE / "deployed", STATE / "failed")):
        return None
    runs = github("/actions/workflows/cd.yml/runs?branch=main&event=workflow_run&status=success&per_page=10")
    for run in runs["workflow_runs"]:
        if run["display_title"] != f"Publish {commit}" or run["conclusion"] != "success":
            continue
        jobs = github(f"/actions/runs/{run['id']}/jobs")["jobs"]
        if any(job["name"] == "publish" and job["conclusion"] == "success" for job in jobs):
            return commit
    return None


def image_ref(service, commit):
    name = f"{REPO.lower()}-{service}"
    token_query = urlencode({"service": "ghcr.io", "scope": f"repository:{name}:pull"})
    with open_url(f"{REGISTRY}/token?{token_query}") as response:
        token = json.load(response)["token"]
    with open_url(
        f"{REGISTRY}/v2/{name}/manifests/{commit}",
        Authorization=f"Bearer {token}",
        Accept="application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, "
               "application/vnd.docker.distribution.manifest.list.v2+json, "
               "application/vnd.docker.distribution.manifest.v2+json",
    ) as response:
        digest = response.headers.get("Docker-Content-Digest", "")
    if not DIGEST.fullmatch(digest):
        raise ValueError(f"Invalid registry digest for {service}")
    return f"ghcr.io/{name}@{digest}"


def main():
    commit = current_release()
    if commit is None:
        return
    with tempfile.TemporaryDirectory(prefix="release-", dir=STATE) as temp:
        bundle = Path(temp)
        for path in ("docker-compose.yml", "deploy/rollout.sh", "deploy/prune-images.sh"):
            url = f"https://raw.githubusercontent.com/{REPO}/{commit}/{path}"
            with open_url(url) as response:
                bundle.joinpath(Path(path).name).write_bytes(response.read())
        refs = (image_ref("api", commit), image_ref("web", commit))
        bundle.joinpath("release").write_text("\n".join((commit, *refs)) + "\n")
        if github("/git/ref/heads/main")["object"]["sha"] != commit:
            return
        result = subprocess.run(["bash", str(bundle / "rollout.sh"), temp], check=False)
        if result.returncode == 42:
            bundle.joinpath("failed").write_text(commit + "\n")
            bundle.joinpath("failed").replace(STATE / "failed")
        result.check_returncode()
        bundle.joinpath("deployed").write_text(commit + "\n")
        bundle.joinpath("deployed").replace(STATE / "deployed")


if __name__ == "__main__":
    main()
