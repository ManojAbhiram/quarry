.DEFAULT_GOAL := help
SHELL := sh

.PHONY: help deploy-check deploy

help:
	@printf '%s\n' 'make deploy-check  Verify a clean checkout of the published main branch.' \
		'make deploy        Build and start Quarry on the production host.'

deploy-check:
	@set -eu; \
		branch=$$(git symbolic-ref --quiet --short HEAD || true); \
		if [ "$$branch" != main ]; then \
			printf '%s\n' 'Deployment must run from the main branch.' >&2; exit 1; \
		fi; \
		changes=$$(git status --porcelain --untracked-files=all); \
		if [ -n "$$changes" ]; then \
			printf '%s\n' 'Deployment requires a clean working tree.' >&2; exit 1; \
		fi; \
		git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main; \
		local_commit=$$(git rev-parse HEAD); \
		published_commit=$$(git rev-parse refs/remotes/origin/main); \
		if [ "$$local_commit" != "$$published_commit" ]; then \
			printf '%s\n' 'Deployment requires HEAD to match the published origin/main.' >&2; exit 1; \
		fi; \
		printf 'Verified published main commit %s\n' "$$local_commit"

deploy: deploy-check
	@set -eu; \
		docker compose --project-name quarry config --quiet; \
		COMPOSE_PARALLEL_LIMIT=1 docker compose --project-name quarry up --build --detach --wait --wait-timeout 180; \
		curl --fail --silent --show-error --max-time 15 http://127.0.0.1:8080/api/ready; \
		docker compose --project-name quarry ps
