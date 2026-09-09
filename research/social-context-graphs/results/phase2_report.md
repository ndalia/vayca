# Phase II controlled memory baselines

- Run: `20260909T032727Z-phase2`
- Questions: 235
- Reasoner: `deterministic_scoring_v1`
- LLM status: **not run**; this is a deterministic offline harness result.

| Architecture            | Accuracy | Non-abstention | Abstention | Evidence recall | Mean docs |
| ----------------------- | -------: | -------------: | ---------: | --------------: | --------: |
| full_context            |   100.0% |         100.0% |     100.0% |          100.0% |    4746.9 |
| bm25                    |    22.1% |           2.7% |     100.0% |           39.0% |      64.0 |
| dense_rag               |    20.9% |           1.1% |     100.0% |           30.8% |      64.0 |
| person_summary          |    49.4% |          50.0% |      46.8% |          100.0% |      50.0 |
| generic_knowledge_graph |   100.0% |         100.0% |     100.0% |          100.0% |    4746.9 |
| static_social_graph     |    20.0% |           0.0% |     100.0% |            0.0% |      76.0 |
| social_context_graph    |   100.0% |         100.0% |     100.0% |          100.0% |     171.9 |

Dense RAG uses local TF-IDF followed by a deterministic LSA projection, not a pretrained embedding model.
Static Social Graph intentionally has no rating or domain-affinity evidence and therefore abstains.
Model-backed comparisons with the same downstream LLM remain the next unverified gate.
