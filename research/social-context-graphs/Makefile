UV_CACHE_DIR ?= .uv-cache
PYTHON ?= UV_CACHE_DIR=$(UV_CACHE_DIR) uv run python
PYTEST ?= UV_CACHE_DIR=$(UV_CACHE_DIR) uv run pytest

.PHONY: install inspect-data preprocess build-graph build-worlds benchmark validate demo test report phase2 phase2-llm experiment

install:
	UV_CACHE_DIR=$(UV_CACHE_DIR) uv sync --dev

inspect-data:
	$(PYTHON) scripts/inspect_epinions.py

preprocess:
	$(PYTHON) scripts/preprocess_epinions.py

build-graph:
	$(PYTHON) scripts/build_social_graph.py

build-worlds:
	$(PYTHON) scripts/build_worlds.py

benchmark:
	$(PYTHON) scripts/generate_benchmark.py

validate:
	$(PYTHON) scripts/validate_benchmark.py

demo:
	$(PYTHON) scripts/run_phase1.py --fixture

report:
	$(PYTHON) scripts/create_report.py

phase2:
	$(PYTHON) scripts/run_phase2.py

phase2-llm:
	$(PYTHON) scripts/run_phase2_llm.py --model gpt-4.1-mini --splits test

experiment:
	$(PYTHON) scripts/run_experiment.py --dataset epinions --model relationship_aware

test:
	$(PYTEST) -q
