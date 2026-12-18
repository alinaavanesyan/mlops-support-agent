PYTHON ?= python3
COMPOSE ?= docker compose
CONFIG ?= candidate
CONCURRENCY ?= 4
RUN ?= experiment-v3
BUDGET ?= 1.88
BENCH = $(COMPOSE) -p nimbusdesk-hw3-bench -f compose.test.yaml -f compose.bench.yaml $(if $(BENCH_CA_FILE),-f compose.bench-ca.yaml)

.PHONY: env up health seed index rag-smoke answer-smoke agent-smoke test test-local lint down clean eval load demo

env:
	$(PYTHON) tools/init_env.py

up: env
	$(COMPOSE) up --build --wait --wait-timeout 900

health:
	$(PYTHON) tools/health.py

seed:
	$(COMPOSE) run --build --rm migrate
	$(COMPOSE) run --build --rm seed
	$(MAKE) index

index:
	$(COMPOSE) run --build --rm rag-migrate
	$(COMPOSE) run --build --rm rag-seed

rag-smoke:
	mkdir -p artifacts
	$(COMPOSE) exec -T app python tools/rag_smoke.py > artifacts/rag-smoke.json

# Explicit opt-in: up to five user requests, each with at most four provider attempts.
answer-smoke:
	$(PYTHON) tools/answer_smoke.py

agent-smoke:
	$(PYTHON) tools/agent_smoke.py

test:
	@trap '$(COMPOSE) -f compose.test.yaml down -v' EXIT INT TERM; \
	$(COMPOSE) -f compose.test.yaml up --build --abort-on-container-exit --exit-code-from tests

test-local:
	.venv/bin/python -m pytest -q

lint:
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .

demo:
	$(PYTHON) tools/demo.py

down:
	$(COMPOSE) down

clean:
	$(COMPOSE) down --volumes

.PHONY: check-config switch regression summarize release-demo release-check
check-config:
	@case "$(CONFIG)" in baseline|candidate) ;; *) echo "Use baseline or candidate"; exit 2;; esac

.PHONY: write-demo
write-demo: check-config
	mkdir -p artifacts
	@trap '$(BENCH) down' EXIT INT TERM; \
	$(BENCH) run --rm --build --user "$$(id -u):$$(id -g)" bench \
	python tools/write_demo.py --config "$(CONFIG)" --out "artifacts/$(RUN)" --budget "$(BUDGET)"

eval load: check-config
	mkdir -p artifacts
	@trap '$(BENCH) down' EXIT INT TERM; \
	$(BENCH) run --rm --build --user "$$(id -u):$$(id -g)" bench \
	python -m nimbusdesk.bench.run $@ --config "$(CONFIG)" --level "$(CONCURRENCY)" \
	--out "artifacts/$(RUN)" --budget "$(BUDGET)" --workers 3

switch: check-config
	CONFIG_PATH=configs/$(CONFIG).toml $(COMPOSE) up -d --no-deps --force-recreate --wait --wait-timeout 600 nimbusdesk app
	$(MAKE) health

regression:
	@trap '$(COMPOSE) -f compose.test.yaml down -v' EXIT INT TERM; \
	$(COMPOSE) -f compose.test.yaml run --build --rm tests pytest -q -p no:cacheprovider \
	tests/test_stream.py tests/test_memory.py tests/test_agent.py tests/test_bench.py tests/test_domain.py tests/test_rag.py tests/test_web.py \
	-k 'stream or memory or confirmation or scope or access or bench'

summarize:
	$(PYTHON) tools/summarize.py artifacts/$(RUN)

release-demo:
	mkdir -p artifacts
	@trap '$(BENCH) down' EXIT INT TERM; \
	$(BENCH) run --rm --build --user "$$(id -u):$$(id -g)" -e LLM_API_KEY= bench python tools/release_demo.py

release-check: test verify-results

.PHONY: verify-results
verify-results:
	$(PYTHON) tools/summarize.py reports/results-v3 --gate --source-revision fbab668c6a9b0c92f04726b914b634402bf26ad6

.PHONY: rag-compare verify-retrieval
RAG_BENCH = $(COMPOSE) -p nimbusdesk-hw3-rag-compare -f compose.test.yaml -f compose.bench.yaml
rag-compare:
	mkdir -p artifacts
	@trap '$(RAG_BENCH) down' EXIT INT TERM; \
	$(RAG_BENCH) run --rm --build --user "$$(id -u):$$(id -g)" -e LLM_API_KEY= bench python tools/compare_retrieval.py

verify-retrieval:
	$(PYTHON) tools/compare_retrieval.py --verify reports/retrieval-comparison.json
