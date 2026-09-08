# VAYCA recommendation platform plan

## Audit snapshot

- The production boundary is the Python FastAPI agent in `services/vayca-agent`; the
  mobile and Fastify surfaces are not the WhatsApp authority.
- PostgreSQL/SQLAlchemy is canonical, with tenant-scoped trips, items, preferences,
  audit logs, agent runs, model calls and feedback already available.
- `services/recommendations.py` already performs bounded OpenAI web search and source-URL
  verification, but it returns model-shaped options directly: there is no normalized place
  entity, configurable pack, deterministic filter/feature layer, or transparent ranker.
- `services/modeling.py` already supplies provider-neutral model tiers and records model
  calls through `ExperienceStore`; this remains the LLM boundary.
- The provider registry already owns search/maps/weather seams. No place provider or durable
  recommendation-specific tables exist yet.

## Phase 1 implemented here

Reuse the existing web-search intake, trip context, model router, tenant-scoped audit trail
and itinerary UI. Add a small provider-neutral recommendation package with:

- versioned JSON/Markdown recommendation packs and startup validation;
- typed requests, places, candidates, feature contributions and results;
- registries for filters, features and ranking strategies;
- deterministic hard filtering and a transparent weighted ranker;
- grounded ranking metadata attached to the existing recommendation response;
- a restaurant pack as the initial editable recommendation philosophy.

No schema migration is needed for this slice: the existing `AuditLog` and `AgentRun` records
capture the run and model provenance. A dedicated candidate/event schema is a later migration
after the response contract is exercised with real users.

## Later phases

1. Add a verified place provider and normalized place cache behind `PlaceProvider`.
2. Persist recommendation requests/candidates/features/events and explicit taste evidence.
3. Add trip/weather/route context providers, diversity reranking and replan integration.
4. Add prompt/model version records, experiments and redacted training-data exports.
5. Add consented social/group signals and learned rankers only after outcome data and evals.

The success criterion for this slice is that changing a pack's weights, questions or prompt
does not require editing the ranking engine, while invalid configuration fails at startup.

## Phase 2 slice implemented next

- `CachedPlaceProvider` adds a bounded, privacy-safe, TTL cache behind the normalized place
  provider protocol; request keys exclude user and trip identities.
- The existing search provider adapter now sanitizes provider metadata at the boundary before it
  becomes a `Place`.
- The coordinator exposes the cached provider automatically when a search provider is registered;
  production's source-checked web-search path remains unchanged until a verified place API is
  configured.
- Cache TTL and size are controlled by `VAYCA_RECOMMENDATION_CACHE_TTL_SECONDS` and
  `VAYCA_RECOMMENDATION_CACHE_MAX_ENTRIES`.
- Explicit recommendation-related notes already stored through the user-memory path are included
  as bounded taste evidence; inferred preferences are never written.

The cache is intentionally process-local. A shared cache and durable recommendation events still
require an explicitly approved schema/provider decision.

## Durable provenance slice

With migration approval, `0012_recommendation_provenance` adds tenant-scoped request, candidate,
feature, and event tables. Successful and failed recommendation runs now write lifecycle records;
candidate snapshots retain filter decisions and explainable feature contributions. Raw media and
hidden chain-of-thought are not stored, and taste evidence is represented by keys to existing
explicit user-memory records rather than copied text.
