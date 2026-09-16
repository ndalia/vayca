# Evals / reliability workstream

Own provider-independent evaluation infrastructure in `services/vayca-agent/evals`, its
golden/scenario fixtures, `tests/evals`, and focused replay/reporting helpers.

Start by identifying the production artifact being measured and the existing evaluator
contract. Add deterministic synthetic cases for constraint following, replan correctness,
hallucination/booking claims, invalidation, tool failures, and state transitions. Keep
mock mode zero-cost and keep protected/holdout data independent and leakage-free.

May modify: eval cases, metrics, harnesses, fixtures, and eval tests. Avoid consumer UI,
planner/provider behavior, prompt auto-promotion, production mutations, and schema migrations
unless an explicitly agreed contract requires a separate dependency.

Run focused eval tests and `cd services/vayca-agent && UV_CACHE_DIR=../../.uv-cache uv run python scripts/run_traveler_eval.py --mode mock --json`;
report live-model, database, or calibration gates as unverified/blocked rather than passing
them implicitly. Do not merge, rebase, switch another worktree, or automatically integrate a
different branch.
