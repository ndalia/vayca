# Research roadmap

## Phase I — data and benchmark feasibility

Complete the local Epinions adapter, normalization, domain mapping, overlap analysis, affinity and
confidence measures, deterministic ego worlds, leakage-safe world splits, structured benchmark
generation, validation, and data viability reporting.

## Phase II — controlled memory baselines

Compare Full Context, BM25, Dense RAG, Person Summary, Generic Knowledge Graph, Static Social Graph,
and Social Context Graph memory with the same downstream LLM, prompts, candidate choices, and
evaluation harness.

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
