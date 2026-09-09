# Social Context Graphs

This is an isolated research project for studying **Social Context Graphs (SCGs)**:
persistent, domain-conditioned, temporal representations of interpersonal relationships for
personalized and group reasoning.

It is conceptually related to VAYCA, but it is not part of the production travel agent. It has
its own Python project, dependencies, configuration, data directories, tests, scripts, and result
runs. Phase I does not require the VAYCA API, mobile app, agent, Supabase, PostgreSQL, WhatsApp,
or an API key.

## Research question

Does explicitly modeling interpersonal relationships improve LLM-agent social-context reasoning
compared with full conversational history, vector RAG, generic knowledge graphs, and static social
graphs?

An SCG edge can be directed, typed, domain-conditioned, temporal, weighted, confidence-scored,
and linked to evidence. The first derived relation is `behavioral_affinity`; the source relation
`explicit_trust` remains separate.

Rating similarity is not trust, and neither is causal influence. This project uses
`explicit_trust` only for a relationship directly present in a source dataset. Similarity inferred
from co-rated items is labeled `behavioral_affinity` or `preference_alignment`; it does not imply
causality.

## Current phase

The research core now has a dataset-independent recommendation path. Epinions, Yelp, and Douban
adapters map into the same canonical users, items, interactions, relationships, and domains;
the recommendation engine then applies the same temporal split, candidate generation, social
conditions, and ranking metrics to each dataset. The original Epinions Phase I/II graph-reasoning
benchmark remains available as a separate leakage-audited experiment.

Generated run history is stored under `results/runs/{run_id}` and is never reused as an input.
The top-level `results/data_viability.*` files are the latest report convenience copies.

## Setup

From this directory:

```bash
make install
```

The equivalent direct command is `UV_CACHE_DIR=.uv-cache uv sync --dev`.

The project requires Python 3.11 or newer. A normal virtual environment also works:

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Data

Place licensed/local source files in the matching directory under `data/raw/`.

Epinions files go in `data/raw/epinions/`:

```text
data/raw/epinions/ratings.csv
data/raw/epinions/trust.csv
data/raw/epinions/item_domains.csv       # optional; without it the domain is unknown
```

The adapter accepts common CSV, TSV, semicolon, and whitespace-delimited headered or positional
files. The default positional rating shape is `user_id item_id rating timestamp`; a five-column
shape is interpreted as `user_id item_id rating helpfulness timestamp`; the timestamped Epinions
release shape is `user_id item_id category_id rating helpfulness timestamp`. Adjust the filenames
and the fourth-column rule in `configs/data.yaml` if the local release differs. The project never
silently downloads a dataset or assumes an unverified URL.

The committed synthetic fixture has five users, three domains, explicit social edges, timestamps,
and one deliberately sparse user's domain coverage. It is enough to exercise the full pipeline
without downloading anything.

Yelp uses the [Yelp Open Dataset](https://business.yelp.com/data/resources/open-dataset/) JSONL
export and expects `user`, `business`, and `review` files.
The adapter preserves review text, business categories, and undirected `friend` relationships.
The Yelp files are not bundled, scraped, or downloaded automatically because access is governed by
Yelp's [developer terms](https://terms.yelp.com/developers/api_terms/20250909_en_us/).

The committed `data/fixtures/yelp/` directory is a tiny synthetic Yelp-shaped fixture: 3 users, 5
businesses, 9 reviews, and 2 undirected friend edges. It is for adapter and pipeline smoke tests,
not for scientific model comparison. Inspect it with `make inspect-yelp-fixture` and run all
recommendation conditions with `make demo-yelp`.

Yelp businesses can have several categories. The adapter retains all normalized categories on each
item, while using the first category as the deterministic canonical `domain_id` for an interaction;
the inspector reports both catalog-category and primary-interaction domain counts.

Douban accepts common local `ratings.csv`/`ratings.dat` files or `user_movie.dat`,
`user_book.dat`, and `user_music.dat`, plus an optional `user_friend.dat`/`friends.csv` file.
Item type/domain is inferred from the source file when it is not explicitly present. The adapter
does not silently claim a source URL or license for third-party Douban mirrors.

The local Epinions export is recorded as `version: local`; it should not be assumed to be identical
to any one public release. The [SNAP Epinions reference](https://snap.stanford.edu/data/soc-sign-epinions.html)
is useful for provenance and confirms that the source relation is directed trust, not friendship.

## Commands

Run these from `research/social-context-graphs`:

```bash
make install
make demo             # complete synthetic Phase I run
make inspect-yelp-fixture
make demo-yelp
make test
```

For local Epinions files:

```bash
make inspect-data     # health, overlap, thresholds, and cross-domain viability
make preprocess       # data/processed/*.parquet
make build-graph      # domain_affinities.parquet
make build-worlds     # worlds.jsonl and world_splits.json
make benchmark        # data/benchmark/{train,dev,test}.jsonl
make validate         # fail-fast benchmark integrity checks
make report           # results/data_viability.{json,md}
make phase2           # offline controlled memory-baseline comparison
make phase2-llm       # explicit OpenAI Responses API run on the test split
python scripts/run_experiment.py --dataset epinions --model relationship_aware
```

The single-command equivalent is:

```bash
uv run python scripts/run_phase1.py --fixture
uv run python scripts/run_phase1.py --input-dir data/raw/epinions
```

The Phase I command intentionally uses only the local Epinions directory. Basic preprocessing,
affinity calculation, benchmark construction, and deterministic recommendation runs require no
LLM or external API.

## Unified recommendation experiments

The final command above is the common entry point. Change only the dataset and model:

```bash
UV_CACHE_DIR=.uv-cache uv run python scripts/run_experiment.py \
  --dataset epinions --model all --max-users 100

UV_CACHE_DIR=.uv-cache uv run python scripts/run_experiment.py \
  --dataset yelp --model relationship_aware --max-users 100

UV_CACHE_DIR=.uv-cache uv run python scripts/run_experiment.py \
  --dataset douban --model relationship_aware --max-users 100
```

Inspect any local adapter before running a recommendation experiment:

```bash
UV_CACHE_DIR=.uv-cache uv run python scripts/inspect_dataset.py \
  --dataset yelp --input-dir data/raw/yelp \
  --output results/yelp_dataset_report.json
```

For a real local Yelp export, place the three JSONL files in `data/raw/yelp/` and run this
inspection first. Use the resulting eligible-user count to choose `--max-users`; do not treat the
committed fixture's results as evidence. Yelp content should remain in local, license-compliant
offline analysis and must not be sent to a generative model unless the applicable license expressly
permits that use.

The supported deterministic conditions are `popularity`, `collaborative_filtering`,
`matrix_factorization`, `history_only`, `random_users`, `direct_social_neighbors`,
`similarity_social_neighbors`, `graph_context`, and `relationship_aware`. Every condition uses
the same leave-last-unique-item-out split and bounded candidate set. Results include Recall@K,
Precision@K, NDCG@K, HitRate@K, MRR, catalog coverage, novelty, diversity, and cold-start cohorts;
per-user rankings are retained for paired statistical analysis. Canonical records are cached under
`data/processed/canonical/<dataset>/`, and experiment output is under
`results/recommendation/<dataset>/`.

For a robustness check, rerun the same command with `--negative-sampling uniform` and a second
`--seed`. The result bundle records the candidate sampler, paired bootstrap intervals, sign-flip
diagnostics, effect sizes, and a `leakage_audit`; a `PASS` audit means the structural checks passed,
not that the result is causal or universally unbiased.

The optional LLM reranker only sees bounded candidates and a reproducible prompt template:

```bash
UV_CACHE_DIR=.uv-cache uv run python scripts/run_experiment.py \
  --dataset yelp --model relationship_aware --max-users 20 --llm \
  --env-file ../../.env --prompt relationship_weighted
```

LLM responses are cached by model and exact prompt in SQLite, and the API key is read without
executing or printing the environment file. Prompt templates live in `prompts/`; changing the
semantic representation does not change evaluation code. The LLM path is networked: obtain
explicit approval before sending non-Yelp real dataset-derived context to an external model;
synthetic fixtures are sufficient to smoke-test the path and cache. Do not send Yelp review or
other Yelp Content to a generative model unless the applicable Yelp license expressly permits it.

## Phase II local harness

`make phase2` evaluates the same generated questions, candidate choices, and world-level splits
with full context, BM25, local dense retrieval, person summaries, a generic knowledge graph, a
static social graph, the Social Context Graph, and a person-summary-plus-SCG composite. The
composite is a proxy for the future product context of a user's own intro plus SCG because the
Epinions export has no profile text. It uses a deterministic scorer so it can run without an API
key. Dense retrieval is a local TF-IDF-to-LSA projection, not a pretrained embedding model; a
same-downstream-LLM comparison remains a later gate.

The latest summary is written to `results/phase2_report.md` and per-question results are kept in
`results/phase2/{run_id}/results.jsonl`.

## Phase II model-backed gate

`make phase2-llm` is an explicit model-backed run. OpenAI remains the default provider, while
Ollama can run locally without an API key. Both paths default to the test split and store the
model, prompt hashes, response hashes, and results under the ignored `results/phase2-llm/`
directory. It is not invoked by tests or by `make phase2`.

For a local run that reads only `OPENAI_API_KEY` from the existing ignored root environment file:

```bash
UV_CACHE_DIR=.uv-cache uv run python scripts/run_phase2_llm.py \
  --env-file ../../.env --model gpt-4.1-mini --splits test
```

For a local Ollama run:

```bash
UV_CACHE_DIR=.uv-cache uv run python scripts/run_phase2_llm.py \
  --provider ollama --model qwen3:8b --splits test
```

Use `--splits train dev test` for a full run or `--question-limit 1` for an architecture
connectivity smoke test. Add `--redact-derived-values` for a label-blind control that removes
affinity weight, support, and confidence from derived-edge text for every architecture while
keeping the same questions.
The default `configs/models.yaml` remains `provider: none`, so ordinary
preprocessing and offline evaluations never make an API call.

Audit a completed run and an optional label-blind control with:

```bash
UV_CACHE_DIR=.uv-cache uv run python scripts/audit_phase2.py \
  --run results/phase2-llm/<run>/results.jsonl \
  --redacted-run results/phase2-llm/<control-run>/results.jsonl
```

The audit reports candidate-position balance, accuracy by question type and gold position,
evidence recall, paired bootstrap intervals, sign-flip diagnostics, and the paired label-blind
comparison. It does not turn this small benchmark into a causal or unbiased estimate.

## Architecture

```text
dataset adapter
      ↓
normalized interactions + observed relationships
      ↓
domain-conditioned affinity and confidence
      ↓
Social Context Graph edges with evidence
      ↓
bounded pseudonymized ego worlds
      ↓
world-level train/dev/test split
      ↓
deterministic structured benchmark
      ↓
future retrieval and same-LLM baseline experiments
```

The normalized core is generic: `Person`, `Item`, `Domain`, `Interaction`, `Relationship`,
`Observation`, `Event`, `Outcome`, and evidence. Travel is not a schema primitive. Restaurants,
electronics, books, workplace data, commerce, synthetic worlds, enterprise collaboration, or a
future opt-in VAYCA dataset can all be represented as domains and interactions.

The dataset boundary is a small `SocialDataset` protocol. `EpinionsDataset` is only the first
adapter. Derived affinity edges are symmetric behavioral estimates stored in a canonical pair
orientation; observed relationships preserve their source and target direction.

## Phase I metrics and safety

The primary initial metric is:

```text
A(i,j,d) = n / (n + lambda) * rho(i,j,d)
```

where `n` is commonly rated items, `rho` is Pearson correlation, and `lambda` defaults to 5 in
configuration. The other available methods are raw Pearson, cosine, and normalized mean absolute
rating difference. Confidence is persisted separately as `1 - exp(-n / k)`.

Worlds are selected and split deterministically with seed 42. A focal user belongs to one split
only. Model-facing questions contain world-local pseudonyms such as Alex and Maya, neutral item
names, and evidence IDs rather than raw user IDs. A question's `query_time` is checked against
every evidence event; future evidence fails validation.

Benchmark questions are created directly from structured data before any conversation generation:

1. `domain_affinity` compares two supported neighbors in one domain.
2. `cross_domain` creates paired questions when the stronger neighbor reverses by domain.
3. `abstention` asks for `INSUFFICIENT_EVIDENCE` when a candidate lacks the configured support.

Validation reports answer/name/domain distributions, answer-position distribution, abstention
ratio, split leakage, answer consistency, evidence membership, and temporal leakage.

## Reproducibility

Every run records the seed, current Git commit, dataset fingerprint, Python version, dependency
versions, merged configuration, timestamp, and a unique run ID in
`results/runs/{run_id}/run_metadata.json`. Run directories are never overwritten. Parquet and
benchmark directories are generated locally and ignored by Git; only the synthetic source fixture,
configuration, code, and small latest reports belong in the repository.

## Future VAYCA boundary

No production API, database migration, deployment, agent prompt, WhatsApp behavior, or
recommendation logic is changed here. If experiments succeed, a later extraction can expose a
narrow interface such as `record_event`, `update_relationships`, and `get_context`; those APIs do
not exist in production yet.

## Research roadmap

See [ROADMAP.md](ROADMAP.md) for the planned baseline and temporal/graph-learning phases.
