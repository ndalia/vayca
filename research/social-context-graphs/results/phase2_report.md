# Phase II controlled memory baselines

- Run: `20260909T060852Z-phase2`
- Questions: 235
- Reasoner: `deterministic_scoring_v1`
- LLM status: **not run**; this is a deterministic offline harness result.

| Architecture | Accuracy | Non-abstention | Abstention | Evidence recall | Mean docs |
|---|---:|---:|---:|---:|---:|
| full_context | 100.0% | 100.0% | 100.0% | 100.0% | 5901.9 |
| bm25 | 22.1% | 2.7% | 100.0% | 33.0% | 64.0 |
| dense_rag | 20.9% | 1.1% | 100.0% | 25.8% | 64.0 |
| person_summary | 48.9% | 50.0% | 44.7% | 100.0% | 57.7 |
| generic_knowledge_graph | 100.0% | 100.0% | 100.0% | 100.0% | 5901.9 |
| static_social_graph | 20.0% | 0.0% | 100.0% | 0.0% | 80.4 |
| social_context_graph | 100.0% | 100.0% | 100.0% | 100.0% | 183.2 |
| person_summary_plus_social_context_graph | 93.2% | 100.0% | 66.0% | 100.0% | 240.9 |

Dense RAG uses local TF-IDF followed by a deterministic LSA projection, not a pretrained embedding model.
Static Social Graph intentionally has no rating or domain-affinity evidence and therefore abstains.
Model-backed comparisons with the same downstream LLM remain the next unverified gate.
