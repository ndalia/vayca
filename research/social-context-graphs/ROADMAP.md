# Research roadmap

## Unified recommendation slice

The canonical dataset schema and Yelp/Douban/Epinions adapters are now in place. The shared
recommendation runner supports popularity, collaborative and matrix-factorization baselines,
history-only, random-user and social-neighbor controls, graph context, relationship-aware
ranking, top-K metrics, cold-start cohorts, and optional cached LLM reranking. Real Yelp and
Douban runs remain data-gated until their permitted source files are supplied locally.

## Phase I — data and benchmark feasibility

Complete the local Epinions adapter, normalization, domain mapping, overlap analysis, affinity and
confidence measures, deterministic ego worlds, leakage-safe world splits, structured benchmark
generation, validation, and data viability reporting.

## Phase II — controlled memory baselines

The offline controlled harness compares Full Context, BM25, local dense retrieval, Person Summary,
Generic Knowledge Graph, Static Social Graph, Social Context Graph, and a Person Summary plus SCG
composite memory with the same prompts, candidate choices, and world-level splits. An opt-in OpenAI Responses API runner now
supports the same-downstream-LLM gate; model-backed results remain separate from deterministic
sanity results.

## Phase III — temporal and recommendation tasks

Add temporal SCG queries, behavioral prediction, recommendation metrics, and a careful MemRec
comparison. Keep observed trust, behavioral affinity, preference alignment, and causal claims
separate.

## Phase IV — learned relationship weights

Evaluate GNN, temporal GNN, and Graph Transformer approaches against the deterministic Phase I
weights, preserving evidence and time boundaries.

## Phase V — task-conditioned retrieval

Learn which people, domains, relationships, and supporting events to retrieve for a query rather
than always materializing a whole world.

## Phase VI — optional VAYCA integration

Only after reproducible research results justify it, extract stable primitives behind a narrow
production interface. VAYCA would be one future consumer, not the schema around which the research
project is designed.
