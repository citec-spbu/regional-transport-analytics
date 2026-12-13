COMPOSE := docker compose
E2E_COMPOSE := $(COMPOSE) -p regional-transport-analytics-e2e

.PHONY: build run run-local stop-volumes stop tools fmt fmt-check vet lint test e2e tidy migrate-up migrate-down migrate-status

build:
	$(COMPOSE) up -d --build
run:
	$(COMPOSE) up -d

run-local:
	$(MAKE) -C backend/orchestrator-service run

e2e: export OSM_OFFLINE_MODE := true
e2e: export POSTGRES_HOST_PORT := 0
e2e: export KAFKA_HOST_PORT := 0
e2e: export MINIO_HOST_PORT := 0
e2e: export MINIO_CONSOLE_HOST_PORT := 0
e2e: export ORCHESTRATOR_HOST_PORT := 0
e2e:
	@set -e; \
	trap '$(E2E_COMPOSE) down --volumes || exit 1' EXIT; \
	$(E2E_COMPOSE) up --build --wait --wait-timeout 120 orchestrator; \
	$(E2E_COMPOSE) run --rm --build --no-deps e2e

stop-volumes:
	$(COMPOSE) down --volumes

stop:
	$(COMPOSE) down

tools fmt fmt-check vet lint test tidy migrate-up migrate-down migrate-status:
	$(MAKE) -C backend/orchestrator-service $@
