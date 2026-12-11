.DEFAULT_GOAL := help
SHELL := sh

COMPOSE := docker compose --project-name quarry
LOCAL_API := uv run --directory apps/api python
PROD_OPS := $(COMPOSE) exec api python -m app.ops
UP := $(COMPOSE) up --detach --wait --wait-timeout 180
VERIFY := curl --fail --silent --show-error --retry 5 --retry-all-errors --max-time 15 http://127.0.0.1:8080/api/ready && $(COMPOSE) ps
RELOAD_WEB_PROXY := $(COMPOSE) exec -T web nginx -s reload
SSH_HOST ?= quarry-prod

.PHONY: help ssh-root deploy-check production-check deploy build build-api build-web
.PHONY: rollout rollout-api rollout-web rollout-env env-image-check env-local env-prod
.PHONY: db-test-local db-check-local db-check-prod db-shell-local db-shell-prod

help:
	@printf '%s\n' \
		'Production host' \
		'  make deploy                   Build and roll out the full stack.' \
		'  make build / make rollout     Build or roll out both services.' \
		'  make build-api / rollout-api  Build or roll out the API.' \
		'  make build-web / rollout-web  Build or roll out the web app.' \
		'  make rollout-env              Apply .env.production to the running API image.' \
		'  make deploy-check             Verify a clean checkout of published main.' \
		'  make env-prod                 Show masked .env.production entries.' \
		'  make db-check-prod            Check the production SQLite database.' \
		'  make db-shell-prod            Open the production database read-only.' \
		'Workstation' \
		'  make ssh-root                 Open a root login shell on the VM.' \
		'  make env-local                Show masked apps/api/.env entries.' \
		'  make db-test-local            Run the database test suite.' \
		'  make db-check-local           Check the configured local SQLite database.' \
		'  make db-shell-local           Open the configured local database read-only.'

ssh-root:
	ssh -t "$(SSH_HOST)" sudo -i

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

production-check: deploy-check
	@$(COMPOSE) config --quiet

deploy: production-check
	COMPOSE_PARALLEL_LIMIT=1 $(UP) --build
	$(RELOAD_WEB_PROXY)
	@$(VERIFY)

build: production-check
	COMPOSE_PARALLEL_LIMIT=1 $(COMPOSE) build api web

build-api build-web: build-%: production-check
	$(COMPOSE) build $*

rollout: production-check
	$(UP) --no-build
	$(RELOAD_WEB_PROXY)
	@$(VERIFY)

rollout-web: production-check
	$(UP) --no-build --pull never --no-deps web
	@$(VERIFY)

env-image-check: production-check
	@set -eu; \
		container=$$($(COMPOSE) ps --quiet --status running api); \
		if [ -z "$$container" ]; then \
			printf '%s\n' 'Start the stack with make deploy before applying env changes.' >&2; exit 1; \
		fi; \
		running_image=$$(docker inspect --format '{{.Image}}' "$$container"); \
		image_tag=$$($(COMPOSE) config --images api); \
		local_image=$$(docker image inspect --format '{{.Id}}' "$$image_tag"); \
		if [ "$$running_image" != "$$local_image" ]; then \
			printf '%s\n' 'An API image is pending rollout. Use make rollout-api to apply it together with the env changes.' >&2; exit 1; \
		fi

rollout-env: env-image-check
rollout-api rollout-env: production-check
	$(UP) --no-build --pull never --no-deps api
	$(RELOAD_WEB_PROXY)
	@$(VERIFY)

env-local: apps/api/.env
env-prod: .env.production
env-local env-prod:
	@sed -nE 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=.*/\2=********/p' "$<"

db-test-local:
	$(LOCAL_API) -m pytest tests/db

db-check-local:
	$(LOCAL_API) -m app.ops --configured check

db-shell-local:
	$(LOCAL_API) -m app.ops --configured sql

db-check-prod:
	$(PROD_OPS) check

db-shell-prod:
	$(PROD_OPS) sql
