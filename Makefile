.PHONY: fault fault-clear drill drain pause resume laptop github-token outside-check outside-check-stop incidents planned-sale prepare-sale end-sale lock-time sell-out capacity autoscale alerts quiet screenshot test-alerts dashboard up down image lint test live baseline live-cluster rollbacks baseline-cluster worker-rate scan

TRIVY := aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36

up:              ## Create the local cluster and install the app on http://127.0.0.1:8080
	./deploy/up.sh

github-token:    ## Give the incident bot its GitHub token. Asks for it without showing it
	./deploy/github-token.sh

outside-check:   ## Report from this laptop when the cluster's monitoring stops. Keeps running
	./deploy/outside-check.sh start

outside-check-stop:
	./deploy/outside-check.sh stop

pause:           ## Stop the cluster on purpose, without an issue. Keeps the data. Also use it before you stop Docker
	./deploy/outside-check.sh pause

resume:          ## Start the cluster again, and then the outside check if it ran before
	./deploy/outside-check.sh resume

down:            ## Delete the local cluster with its data, and stop the test database
	./deploy/outside-check.sh stop
	kind delete cluster --name tickets
	docker compose down

image:
	docker compose build api

PROMTOOL := docker run --rm -v $(CURDIR)/deploy/chart:/chart:ro -w /chart/tests --entrypoint promtool prom/prometheus:v3.17.0

lint:
	cd app && uv run ruff check . && uv run ruff format --check .
	helm lint --quiet deploy/chart -f deploy/chart/values-local.yaml --set image.tag=lint

test-alerts:     ## Each alert fires and clears on made-up data
	$(PROMTOOL) test rules alerts_test.yaml

dashboard:       ## Open Grafana on http://127.0.0.1:3000 until Ctrl+C
	kubectl --context kind-tickets port-forward -n monitoring service/monitoring-grafana 3000:80

test:            ## Order rule tests against real Postgres
	docker compose up -d --wait postgres
	cd app && uv run pytest

live: image      ## 200 buyers for 100 tickets, and a worker killed during payment
	cd app && uv run python -u checks/buyers.py
	cd app && uv run python -u checks/worker_kill.py

baseline: image  ## p95 of POST /orders with 20 users, 3 runs
	cd app && uv run python -u checks/baseline.py

live-cluster:    ## Delete a pod, deploy and roll back while users buy tickets. Needs make up
	cd app && uv run python -u checks/cluster_changes.py

rollbacks:       ## 5 rollbacks under load with client retries off. Needs make up
	cd app && uv run python -u checks/rollbacks.py

baseline-cluster: ## p95 on the cluster with 1 and then 2 API replicas. Needs make up
	cd app && uv run python -u checks/baseline.py --cluster

alerts:          ## Cause a real fault for each alert and time it, about 15 minutes. Needs make up
	cd app && uv run python -u checks/alerts.py

incidents:       ## Alerts to issues with GitHub, the bot and Prometheus down. Uses a fake GitHub. Needs make up
	cd app && uv run python -u checks/incidents.py

laptop:          ## The outside check as a service: a rejected token, pause and resume. Uses a fake GitHub. Needs make up
	cd app && uv run python -u checks/laptop.py

fault:           ## Start a drill: make fault NAME=bad-release, connections, worker-stop or node-lost
	cd app && uv run python checks/faults.py start $(NAME)

fault-clear:     ## Undo any drill. Safe to repeat
	cd app && uv run python checks/faults.py clear

drill:           ## A whole drill with load and times: make drill NAME=... Opens a real issue. ARGS=--fake does not
	cd app && uv run python -u checks/drill.py $(NAME) $(ARGS)

drain:           ## Drain an app node during sales. The disruption budget keeps an API pod ready. Needs make up
	cd app && uv run python -u checks/drain.py

quiet:           ## No alert fires during a normal run, a deploy and a rollback. Needs make up
	cd app && uv run python -u checks/quiet.py

screenshot:      ## Save docs/images/dashboard.png. Needs make up and Chrome
	cd app && uv run python -u checks/screenshot.py

capacity:        ## Raise the load until a target is missed, about 35 minutes. Needs make up, deletes its orders
	cd app && uv run --group load python -u checks/capacity.py many 3000 4000@300 5000@300 6000@300
	cd app && uv run --group load python -u checks/capacity.py hot 2000 3000@300 4000@300

sell-out:        ## Sell 8,000 seats while 20% of payments fail. Needs make up, deletes its orders
	cd app && uv run --group load python -u checks/capacity.py hot 1500 --seats 8000 --failing 0.2

prepare-sale:    ## Run 6 API pods from now on. Use it a few minutes before a planned sale
	./deploy/api-minimum.sh 6

end-sale:        ## Go back to at least 2 API pods after a planned sale
	./deploy/api-minimum.sh 2

lock-time:       ## How long an order holds its event's row. Needs make up, deletes its orders
	cd app && uv run --group load python -u checks/lock_time.py 3000 4000

autoscale:       ## Jump to 4,000 users, watch API pods grow and shrink. Needs make up, deletes its orders
	cd app && uv run --group load python -u checks/autoscale.py

planned-sale:    ## The same jump after make prepare-sale. Must meet every target
	cd app && uv run --group load python -u checks/autoscale.py --prepared

worker-rate:     ## Orders 1, 2 and 3 workers finish per second. Needs make up, deletes its orders
	cd app && uv run python -u checks/worker_rate.py

scan: image      ## Fails on fixable high or critical vulnerabilities
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache \
		$(TRIVY) image --quiet --scanners vuln,secret --ignore-unfixed \
		--severity HIGH,CRITICAL --exit-code 1 tickets:local
