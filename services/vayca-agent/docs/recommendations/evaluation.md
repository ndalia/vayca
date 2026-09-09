# Evaluation

The offline route golden cases live in `evals/recommendation_route_golden.json` and are exercised by `tests/recommendation/test_route_golden.py`. `evals/recommendation_metrics.py` reports measured result count, route compatibility, median/average detour, and itinerary-window violations.

The schema and provider adapter tests cover tenant-scoped foreign keys, restricted Google normalization, duplicate identity handling, route telemetry, and policy profile selection. Live Google/Postgres checks require credentials and are intentionally not run by the unit suite.
