.PHONY: up down image lint test live baseline scan

TRIVY := aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36

up: image        ## Start the app on http://127.0.0.1:8000
	docker compose up -d --wait api worker

down:            ## Stop the app and keep its data
	docker compose down

image:
	docker compose build api

lint:
	cd app && uv run ruff check . && uv run ruff format --check .

test:            ## Order rule tests against real Postgres
	docker compose up -d --wait postgres
	cd app && uv run pytest

live: image      ## 200 buyers for 100 tickets, and a worker killed during payment
	cd app && uv run python -u checks/buyers.py
	cd app && uv run python -u checks/worker_kill.py

baseline: image  ## p95 of POST /orders with 20 users, 3 runs
	cd app && uv run python -u checks/baseline.py

scan: image      ## Fails on fixable high or critical vulnerabilities
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache \
		$(TRIVY) image --quiet --scanners vuln,secret --ignore-unfixed \
		--severity HIGH,CRITICAL --exit-code 1 tickets:local
