# Replan / planner workstream

Own the canonical itinerary planning and replanning path in
`services/vayca-agent/src/vayca_agent/services/itinerary_replanning.py`, its adjacent
planning services, route adapters, and focused Python tests.

Start by tracing the route → service → repository → revision/audit path and reading the
existing tests. Keep traveler constraints request-scoped, preserve booked/fixed items,
keep proposals revision-bound and idempotent, and never claim a simulated action booked or
cancelled a real reservation.

May modify: canonical planner/replan service code and focused tests/docs. Avoid: visual
redesign, provider implementation, consumer UI, broad refactors, and Alembic migrations
unless the task explicitly owns an agreed schema contract.

Run the smallest relevant `uv run pytest`/Ruff checks; use the dedicated `vayca_test`
database for integration tests. Report any shared API or contract change explicitly. Do
not merge, rebase, switch another worktree, or automatically integrate another branch.
