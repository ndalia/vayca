# Integrations workstream

Own external travel/data seams in `services/vayca-agent/src/vayca_agent/providers`, the
provider registry and normalization/error contracts, plus focused provider tests. This
includes flights, weather, maps, search, storage, and simulated execution boundaries.

Start by tracing the configured provider selection and the caller that consumes its typed
result. Keep fake/local providers credential-free for development and tests, make freshness
and unavailable/error states explicit, and preserve evidence/provenance instead of filling
unknown values with guesses.

May modify: provider protocols/adapters, registry/config selection, normalization, and
provider tests/docs. Avoid high-level planner behavior, consumer UI, and database migrations
unless an agreed shared interface requires a separately reviewed change.

Run focused provider tests, Ruff, and the relevant mock/evidence checks without paid live
calls. Report any shared provider contract change explicitly. Do not merge, rebase, switch
another worktree, or automatically integrate a different branch.
