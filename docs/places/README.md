# VAYCA Places Knowledge Base

Read [the audit and implementation plan](implementation.md) first. This is a backend
foundation in the existing Python travel agent. It adds no new mobile/web interface
and does not automatically approve itinerary edits. The existing WhatsApp conversation
remains the user-facing entry point for this authority.

## Data ownership and storage

`places.id` is the VAYCA UUID, independent of FSQ, Google, and action providers. It
may have zero external identities. Existing tenant boundaries remain authoritative;
external identifiers are unique per tenant/provider/external ID. A future shared
public identity layer must explicitly separate public directory records from private
user contributions; this change does not pool tenant data.

Large FSQ releases stay in Parquet. A configured corpus adapter queries a bounded
geographic/category subset, and only selected candidates are materialized into the
hot PostgreSQL index. No world-sized import into transactional tables is necessary.
PostGIS supplies radius, bounding-box and corridor operations over indexed coordinates.
Provider release/version and source metadata accompany materialized records.

The corpus interface is separate from the ranking engine. To add another corpus,
normalize its records to the shared corpus place/delta contracts and implement its
query methods. The planner should not learn that provider's schema. Releases are
operator-selected rather than hardcoded to a date. FSQ delta actions add, update,
remove or redirect external identity; historical VAYCA observations and events must
survive provider removal/merges. Ambiguous entity matches require review rather than
automatic collapse.

## Facts, costs and feasibility

Directory identity is separate from observations. Each observation carries a source,
observation time, freshness/validity and confidence/provenance. Contradictions remain
available; resolving a fact does not overwrite its evidence. Different fact types
have different freshness requirements. A low-confidence user correction contributes
evidence without becoming universal truth.

Opening hours use a place timezone and normalized weekly intervals, with specific
calendar-date overrides, closures and freshness. The visit check includes duration
and a safety buffer. Unknown, stale or weak hours remain explicit. A venue open at
arrival may still fail because it closes before the visit ends.

Costs use Decimal monetary ranges, currency, unit and confidence. Coarse price levels
are separate from monetary estimates. Unknown prices are never free. A hard budget
requires conservative cost validation; a soft budget can return an explained budget
warning. No exchange rate is invented. Actual spending is evidence for remaining-day
replanning rather than an LLM arithmetic instruction.

A deterministic day builder selects from locally ranked candidates and validates
hours, dates, travel gaps, reservation/ticket times and budgets. It is a bounded greedy
planner, not a claim of globally optimal routing. Replanning uses the supplied current
facts and actual spend; tiredness reduces flexible travel/visit demands. Fixed
commitments must remain visible even when a violation cannot be repaired.

## Learning from outcomes

The durable inputs are raw events and observations. Feature sets, rankings, embeddings
and caches are replaceable derived products. Explicit taste values use extensible
attribute names, not one database column per preference. `places.preference_observed`
events preserve input history while `Preference[places.taste]` is the current projection.

`places.interaction` events retain place, actor, trip, timestamp, event kind and context.
This supports the recommendation funnel, rejection/removal, visits and later opinions.
Clients should include the recommendation/run ID, rank and itinerary sequence in
context when they are known. Idempotency keys prevent delivery retries from inflating
outcomes. Events default to private. Friend sharing is explicit and still requires a
real authorized social relationship; friend affinity and taste similarity are separate.

A save, visit, post-visit opinion, retention or replan-away event can contribute distinct
features. The evidence must remain available when weights or models change. A public
star rating is one feature and cannot substitute for route, feasibility and personal
context. Explanation text should cite actual feature/fact evidence. Do not turn an
observed itinerary sequence into a permanent causal place-to-place relationship.

The MVP provides the inputs for later contextual acceptance/retention/visit rates,
user-user taste models, duration/spend distributions and learned place pairings. Those
larger learned systems require sufficient authorized data and offline evaluation.

## Enrichment and provider policy

Local hot candidates come first; the open corpus supplies missing coverage. The engine
reduces and ranks candidates before optional finalist enrichment. Providers receive
only missing decision-critical fields when their API supports field selection. The
candidate stage, fields, request count, reason and cost estimate belong in telemetry.
When the external budget is exhausted or a provider fails, local facts and explicit
uncertainty remain usable.

Google enrichment is disabled by default. Google IDs may be retained; other content
must pass provider-specific storage and display rules. Request-only content must not
leak through a saved recommendation response, log, fact or itinerary snapshot. A TTL
alone is not proof of permission. Review the current applicable contract and the
[official Google policy](https://developers.google.com/maps/documentation/places/web-service/policies)
before enabling it for a user-facing deployment. Attribution is required with displayed
Google-derived content; terms differ by billing region.

Knowledge providers return facts. Action providers supply capabilities/deep links.
Neither owns canonical place identity. Adding a future reservation or ticket provider
must not add provider-specific identity columns or make booking mandatory. No merchant
or booking integration is included in this foundation.

## Runtime configuration

The service settings accept:

| Variable                           | Default | Purpose                                        |
| ---------------------------------- | ------- | ---------------------------------------------- |
| `PLACES_CORPUS_MANIFEST`           | unset   | Operator-selected cold corpus configuration    |
| `PLACES_GOOGLE_ENRICHMENT_ENABLED` | false   | Explicitly opt into finalist Google calls      |
| `PLACES_MAX_EXTERNAL_CALLS`        | 2       | Maximum calls for one operation                |
| `PLACES_MAX_EXTERNAL_COST`         | 0.05    | Maximum estimated provider spend per operation |
| `PLACES_DAILY_PROVIDER_CALLS`      | 20      | Maximum reserved calls per user/day/provider   |
| `PLACES_DAILY_PROVIDER_COST`       | 1.0     | Maximum reserved USD per user/day/provider     |
| `PLACES_CANDIDATE_LIMIT`           | 100     | Bounded local retrieval                        |
| `PLACES_FINALIST_LIMIT`            | 8       | Maximum candidates reaching enrichment         |
| `GOOGLE_ROUTES_ENABLED`            | false   | Opt into verified Google road/transit times    |

The service atomically reserves the estimated finalist calls and cost in
`place_provider_budgets` before contacting a provider. Reservations are scoped by
tenant, authenticated user, local calendar date and provider; exhausted quotas fall
back to local evidence and never make a paid call. These limits are reservations, not
provider invoices, so calibrate them against the applicable contract and monitor use.

## API ownership

The `/itinerary/api/places` routes use the existing expiring itinerary bearer grant.
Tenant, user and trip are recovered from that grant and checked again inside each
transaction. Body/header owner IDs do not authorize access. Responses use `no-store`.
The foundation currently exposes explicit preference and interaction operations:

- `POST /preferences`: `idempotency_key`, `attributes` (finite values from -1 to 1).
- `POST /interactions`: `idempotency_key`, `place_id`, `event_type`, optional
  `occurred_at`, `context`, `share_with_friends` (false by default).

Use a fresh idempotency key for a new action; retries use the original key. Reusing a
key for different evidence is rejected. Raw trip media, secrets and provider payloads
do not belong in interaction context.

## Verification and deployment

Use a **disposable** local `vayca_test` database with PostGIS available. Tests drop
application tables. Never point the test URL at trip data.

```sh
export TEST_DATABASE_URL='postgresql+psycopg://vayca_test:vayca_test@127.0.0.1:5432/vayca_test'
sh tools/check-ci.sh all
```

Local Compose and CI use a PostGIS image. Existing managed deployments must enable
PostGIS before applying the new Alembic migration. Production migrations, global
corpus downloads and paid provider calls are separate rollout actions; the deterministic
tests must not require live Google or a full global dataset.

The corpus manifest is server-controlled JSON, for example
[`places-corpus.example.json`](../../services/vayca-agent/places-corpus.example.json).
Point `release_path` at a licensed Parquet file/glob or supported object-storage path,
set its release identifier, list delta files in chronological order, and include a
`license` object with non-empty `name`, HTTP(S) `url`, and `attribution`. Manifests without
that attestation are rejected and the request stays on hot canonical places. The HTTP
caller cannot choose a filesystem path or provider URL. Keep the manifest and source
files outside the repository when they contain local or licensed data. The corpus
inspection CLI accepts the same manifest or requires explicit license flags for a
direct release path.

## Day planning and replan operations

- `POST /itinerary/api/places`: create a user-origin place (`name`, coordinates,
  `category`, optional `address`/`city`) without requiring any external ID.
- `POST /itinerary/api/places/observations`: append an idempotent private user fact.
  Supported input types are `opening_hours`, `cost_estimate`, `expected_duration`
  and `dietary`. The server supplies the user source, confidence and retention policy.
- `POST /itinerary/api/places/day`: generate a validated draft from local knowledge.
  Required inputs are `day`, timezone-aware `start_at`/`end_at`, IANA `timezone`,
  `latitude`, `longitude`, and `budget` (currency plus hard/soft limit). Optional inputs
  include `travel_mode` (`walking`, `driving` or `transit`), radius, category labels,
  maximum stops/travel, safety buffer and dietary needs.
- `POST /itinerary/api/places/replan`: supply the returned `plan_id`, `now`,
  `unexpected_spend`, `tired` and an `idempotency_key`. The service reloads the owned
  plan and current permissible facts. Spending deltas accumulate across successive
  replans; repeating the same request does not add the spend twice.

Day planning stores a draft/run event and recommendation funnel evidence. It does not
silently insert approved trip items. This new endpoint is independently callable using
an existing itinerary grant; the older WhatsApp discovery flow is not switched over
by this change. A later UI rollout can call it without creating another identity store.

The versioned [`policy.json`](../../services/vayca-agent/src/vayca_agent/places/policy.json)
contains replaceable MVP feature/outcome weights and conservative walking assumptions.
They are an initial inspectable policy, not a learned model. Adjust through reviewed
configuration changes and evaluate against the preserved outcomes. Provider cost
reservation is a configurable estimate, not a quoted Google price.

The planner uses a configured route provider for road/transit times only when that
provider marks its result verified. With Google Routes disabled or unavailable, it uses
the deterministic PostGIS-distance fallback and records `travel_time_source` as
`postgis_distance` and `travel_time_verified` as `false` in the plan telemetry and visit
metadata. The fallback does not establish road connectivity, transit timetables, traffic
or accessibility. Google Routes remains disabled by default; enabling it requires the
existing Places key and current Google contract/attribution review.

Similar-taste signals are currently read from explicit `SIMILAR_TASTE` graph edges,
and only friend-authorized shared outcomes are consumed. The system does not infer
stranger preferences from private data. Learned cross-user taste models, public social
consent, calibrated duration/spend distributions and learned sequence recommendations
remain follow-on work.

## Reproduce the SF scenario

The fixture's places, prices and hours are synthetic; the test makes no live API call
and does not download a global release. It builds a real Parquet file, materializes
canonical UUIDs into real PostGIS, and verifies cold start, personalized reordering,
field-minimized enrichment and a $25/tired replan.

```sh
cd services/vayca-agent
UV_PROJECT_ENVIRONMENT=.venv-ci uv sync --frozen --python 3.12
# TEST_DATABASE_URL must point to your disposable local vayca_test database.
UV_PROJECT_ENVIRONMENT=.venv-ci uv run --frozen pytest tests/places/test_vertical_slice.py -q -s
UV_PROJECT_ENVIRONMENT=.venv-ci uv run --frozen pytest tests/places -q

# Inspect a configured local/open FSQ release without materializing the world:
UV_PROJECT_ENVIRONMENT=.venv-ci uv run --frozen python scripts/places_corpus.py \
  --manifest /etc/vayca/places/manifest.json \
  radius --latitude 37.77 --longitude -122.42 --radius-meters 3000 --limit 20
```

Apply schema changes with the repository's existing Alembic migration workflow after
reviewing the target environment. `0019_places_corpus` creates `place_facts`, enables
PostGIS and creates geometry/geography indexes. `0020_places_provider_budgets` adds
durable provider reservations and refuses to discard them during downgrade. The
existing canonical-place, external-identity and recommendation tables are reused.

## Observability and next rollout gates

Each saved generation includes hot/cold/materialized counts, pre-enrichment/finalist
counts, provider attempts, fields/stage/reason/status, estimated cost, selected count,
unknown-hours count and external calls/cost per selection. Ranked events retain feature
contributions and policy version. Raw outcomes include accepted/rejected, retained,
visited, liked/disliked and replan removals, with actor/trip/sequence context. These
records support later contextual funnel metrics without replacing the source events.

Next rollout steps: import a licensed destination slice, calibrate local monetary and
hours priors, verify real route times, and review Google contract/attribution if enabled.
The grant-protected routes are available to the existing WhatsApp authority; native
mobile calling is intentionally deferred. No production deployment, full global import,
or paid API verification is implied by the local test results.

## Extending the foundation

- **Corpus:** implement `PlaceCorpus`, return normalized `CorpusPlace` records and
  `CorpusDelta` changes, and pass the adapter to `generate_day`. Keep schema parsing
  in the adapter. `PlaceStore.apply_corpus_delta` updates the hot identity mappings
  while preserving Vayca facts and events.
- **Enrichment:** implement `EnrichmentProvider.enrich`, declare normalized fact to
  field mappings in `EnrichmentPolicy`, and return an `EnrichmentResult` or a supported
  normalized provider response. Add a provider-specific response normalizer for a
  different wire format. Keep calls after finalist reduction and explicitly review
  retention permissions before allowing any durable fact source.
- **Fact:** append a `PlaceFactRecord` through `record_fact`; define the structured
  value, freshness requirements and validation for its type. Extend the authenticated
  observation allowlist only when users should be allowed to submit that fact.
  `resolve_facts` preserves competing observations and returns resolved evidence.
- **Ranking feature:** compute a `FeatureValue` in `build_features` from authorized
  evidence, add a reviewed weight to the versioned policy, and assert its contribution
  with a counterexample. Preserve the source event and run context so the feature or
  ranker can later be recomputed or replaced.
- **Action provider:** use the existing action/proposal flow and a provider capability
  or external identity mapping attached to the Vayca UUID. Keep reservation execution
  behind that flow's approval boundary; do not create another canonical place table.

The raw event context can retain an ordered itinerary sequence and predecessor/successor
IDs. This is training evidence, not an inferred universal pairing edge. Similarly,
actual spend and duration observations are retained inputs; distributions and contextual
conversion-rate aggregates should be versioned derived projections once sample sizes
justify them. No new cache or graph database is required for this MVP.
