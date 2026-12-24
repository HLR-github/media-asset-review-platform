SHELL := /bin/bash
COMPOSE ?= docker compose
PY ?= .venv/bin/python
PYTEST ?= $(PY) -m pytest

.PHONY: up down migrate seed test cov lint ci verify prod-up backup-drill clean logs shell lan-url

up:            ## start local stack (db, redis, object store, api, worker, caddy)
	$(COMPOSE) up -d --build

down:          ## stop local stack, keep named volumes/data
	$(COMPOSE) down

migrate:       ## upgrade database schema
	$(COMPOSE) run --rm api flask --app wsgi db upgrade

seed:          ## reset demo password hashes and ensure synthetic demo data exists
	$(COMPOSE) run --rm api python scripts/seed_demo.py

test:          ## pytest (real MySQL/Redis/S3 credentials come from .env)
	$(PYTEST) -q

cov:           ## run tests with coverage gate (>=80%)
	$(PYTEST) --cov=app --cov-report=term-missing --cov-report=xml

lint:          ## static checks
	$(PY) -m ruff check app scripts tests

ci: lint cov   ## lint + coverage gate

verify:        ## health + API acceptance smoke (requires running local stack)
	$(PY) scripts/verify.py

prod-up:       ## production-style compose: only Caddy is bound to 127.0.0.1:8080
	@test -f deploy/.env.production || (echo "copy deploy/.env.production.example to deploy/.env.production and fill secrets" && exit 1)
	$(COMPOSE) --env-file deploy/.env.production -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build

backup-drill:  ## enqueue backup for current versions, run reconciliation and verify objects
	$(PY) scripts/backup_drill.py

logs:
	$(COMPOSE) logs -f --tail=200

lan-url:       ## print this Mac's LAN URL for other devices (needs WEB_BIND_ADDRESS=0.0.0.0)
	$(PY) scripts/lan_url.py

shell:
	$(COMPOSE) exec api bash

clean:         ## remove local caches/temp files only (never data volumes)
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache htmlcov .coverage coverage.xml
	@echo "kept named Docker volumes and database data"
