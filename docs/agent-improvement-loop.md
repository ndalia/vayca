# Travel-agent reliability and offline improvement

The architecture baseline is in [current-agent-architecture.md](current-agent-architecture.md).
The implementation keeps Python as the canonical authority and preserves explicit
proposal acceptance, scoped ownership, revision checks and undo.

## Execution evidence and privacy

`services/execution_trace.py` adds nested OpenTelemetry API spans and one bounded
JSON log record per root execution. It uses the existing logging formatter and
links model-call records to the current trace ID. No collector or remote endpoint
is required on the user request path. An exporter must be configured separately
by the host to send OpenTelemetry spans to a tracing backend.

The operational trace allows only model/prompt/tool labels, usage/cost metadata,
latency, success and counts. It intentionally excludes raw messages, itinerary
addresses, arbitrary provider responses and exception text. Full scoped run data
remains in the existing `ExperienceStore` behind its tenant/user authorization.
`evaluation_trace` creates metadata-only exports only for explicitly training-eligible,
consented, redacted records with `contains_pii=false`. It never flips those flags.
A human-reviewed synthetic reconstruction is needed to turn private itinerary
content into a shareable behavioral case; stripping known field names is not a
claim that arbitrary prose has been anonymized.

## Boundaries

- Canonical tools are ordinary local async calls; optional MCP registration reuses
  the official Python SDK. Lab fixture MCP remains separate from live providers.
- Deterministic validation remains authoritative over subjective judge scores.
- Optimization executes offline. Security, schemas, database writes, validators,
  privacy and provider adapters are not optimizer parameters.
- A prompt candidate is an experiment until held-out validation and explicit
  promotion review establish improvement without hard-constraint regressions.
- Credential-free tests demonstrate deterministic/SDK behavior, not live provider
  accuracy or a successful paid model optimization.

## Deferred product follow-ups

- **Provider-neutral paid exclusion:** shelved until trip-generation reliability is
  measured. The eventual slice should represent `exclude_paid` as a traveler-owned
  hard constraint, filter paid candidates before ranking, preserve already-booked
  commitments, and expose the provider-neutral field through each place adapter.
  It should ship with candidate-filter and acceptance tests rather than being folded
  into the replan optimizer.
- **Cloud Run cost:** production intentionally keeps one CPU-active `vayca-agent`
  instance because it runs the durable inbox/outbox worker in the service process.
  Do not switch it to scale-to-zero or CPU throttling until live delivery and worker
  heartbeat checks prove a separate worker path. First verify deployed services,
  revisions, Cloud SQL tier, and any unused GKE/TypeScript resources with the
  authenticated inventory commands in `docs/VAYCA_CLOUD_RUN.md`; idle duplicate
  resources and rollout overlap are safer savings targets than changing the worker
  lifecycle.

## Upstream libraries

- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [Official GEPA adapter guide](https://gepa-ai.github.io/gepa/guides/adapters/)
- [OpenTelemetry Python instrumentation](https://opentelemetry.io/docs/languages/python/instrumentation/)

## Canonical tools and provider substitution

`vayca_agent.travel_tools.TravelTools` wraps the existing `PlaceProvider`,
`RoutingProvider`, `WeatherProvider`, and optional `FlightProvider` contracts.
It exposes `search_places`, `get_place_details`, `get_opening_hours`, `get_route`,
`estimate_travel_time`, `get_weather`, and, when configured, `get_flight_status`.
Existing normalized `Place`, `OpeningHours`, `RouteEstimate`, `WeatherForecast`,
and `FlightObservation` types are the response contracts. Unknown hours and
unverified route estimates remain explicitly uncertain.

Google Places remains behind the existing place adapter. The existing maps
adapter accepts the configured maps provider and normalizes its route result;
weather and flight providers retain their existing service configuration. To add
another provider, implement the corresponding existing protocol and inject it
into `TravelTools`; do not add provider payload parsing to the planner. The host
still authenticates the user and tenant and supplies appropriately scoped
providers. This local facade is not a replacement for API authorization.

`create_mcp_server(tools)` registers the same operations with official FastMCP,
including typed output schemas and read-only annotations. The fixture smoke uses
real stdio MCP transport; production requests continue to use local provider
calls and existing caches. The facade's `max_calls` limits operations, while the
existing search request budget limits calls within the place adapter.

Weather changes now project the existing normalized `WeatherForecast` into the
request-scoped `ReplanWeatherEvidence` state. The API and WhatsApp replan paths
make a best-effort provider refresh through either the location capability or an
itinerary coordinate; if a provider is unavailable, the user's explicit report
remains actionable as lower-confidence `authority=user_report` evidence. A
provider result is retained as `provider_condition` when it disagrees rather than
silently replacing the report. Future weather-sensitive items acquire a
`context:weather` dependency, known indoor replacements are preferred, and
acceptance rejects a replacement whose provenance still marks it as
weather-sensitive during poor weather. Completed, fixed, and indoor items are
preserved unless another dependency invalidates them. Provider refreshes are
accepted only when the normalized forecast covers the resolved local target day;
coordinate fallback is scoped to items on that day. Evidence carries the
resolved local target date and provider fetch time, and acceptance rejects a
mismatched target day.

## Reproducing the isolated checks

From the repository root, with Python 3.12 and uv installed:

```sh
UV_CACHE_DIR=/private/tmp/vayca-evals-uv-cache ./scripts/tools test
UV_CACHE_DIR=/private/tmp/vayca-evals-uv-cache ./scripts/prompts show replan-v1
UV_CACHE_DIR=/private/tmp/vayca-evals-uv-cache ./scripts/optimize replan --budget smoke
```

The optimizer requires `OPENAI_API_KEY` and refuses unknown model prices. Smoke,
small, and standard runs cap estimated model spend at $0.10, $0.50, and $2.00,
respectively, with separate model-call and example-evaluation limits. Task and
reflection calls share the accounting path; validation replay also counts against
the evaluation limit. No final-test examples enter optimization.

The first component is explicitly an **offline intent interpretation experiment**:
it converts a user change into the existing typed `ReplanIntent` and evaluates the
real deterministic repair path. The current production parser remains in place.
Candidate records are immutable, include parent/run provenance, and do not activate
a new production prompt. Promotion checks require validation evidence bound to the
exact prompt text hash, model, lineage and optimization run, and reject missing
quality, safety, latency or cost evidence.

## Deterministic evaluation boundary

`evals.itinerary_checks.evaluate_itinerary` consumes the existing typed `Visit`
records and delegates hours, overlap/travel, reservation, dates, and budget checks
to `places.constraints.validate_itinerary`. It adds explicit per-visit walking
limits, verified dietary attributes, and excluded-place IDs. Missing hours,
prices, walking evidence, or required dietary evidence fail closed. It does not
infer a restaurant's dietary suitability from its name or treat unknown costs as
free. This scorer is available to evaluation callers; adding it does not silently
change the product's existing treatment of uncertain provider data.

The new `domain/replan.py` records explain a single proposal's impact on existing
`TripItem` IDs. They do not introduce a second itinerary store or generic graph.
Existing recommendation state continues to control generation; the new records
carry request-scoped preference authority and item-level reasons in the existing
proposal/audit payload. No database migration is needed.

## Evaluation commands

```sh
./scripts/eval replanning --output /private/tmp/replanning.json
./scripts/eval trip-generation --output /private/tmp/generation.json
./scripts/eval all --output /private/tmp/all-evaluations.json
./scripts/eval compare /private/tmp/baseline.json /private/tmp/candidate.json
```

Replanning evaluates the production intent/dependency-selection boundary against
48 synthetic cases split by scenario family into 24 train, 12 validation and 12
test examples. These are **selection metrics**, not proof that a final repaired
itinerary satisfies every route, hours, dietary and budget constraint. The
independent canonical regression also exercises the actual replacement scheduler.
The generation command reuses 39 existing generation and provider-fixture tests;
a new generation prompt dataset and generation GEPA adapter are not implemented.
The CLI exits nonzero on failed cases; a completed benchmark is not a passed one.

`evals.replan_evaluation.judge_replan_case` reuses the existing structured traveler
judge and evidence-span verification. Its subjective signal cannot clear a hard
failure. The default CLI does not invoke a paid judge. `compare` reports matching
case hashes and metric deltas without claiming promotion eligibility. Full prompt
promotion review uses `prompt_registry.promotion_report` with immutable records
and all required validation dimensions.

## Observed benchmark results

The recorded baseline uses archived source from `dc0eedb`; the implementation and
baseline are evaluated against identical v3 case hashes. The complete aggregate,
split, per-case failure, and source-hash evidence is in
[agent-evaluation-results.json](agent-evaluation-results.json).

| Selection metric            | Baseline | Current implementation |
| --------------------------- | -------: | ---------------------: |
| Hard-pass cases             |   6 / 48 |                26 / 48 |
| Score                       |    0.125 |                  0.542 |
| Preservation rate           |    0.784 |                  0.862 |
| Invalidated-decision recall |    0.917 |                  0.875 |
| Collateral change rate      |    0.347 |                  0.217 |
| Change satisfaction         |    0.685 |                  0.766 |

No baseline-passing case became a failure. Recall declined on unsupported explicit
named-item moves, where the old broad invalidation selected requested items along
with unrelated items. Those requests now remain unresolved. This is still a
measured recall regression, and the promotion policy would surface it.

Version 3 fixes case-hash coverage and freezes seed 17. Entire wording families
remain together. Validation holds out families 1, 3, 5 and 7; final-test families
12–15 remain untouched and are excluded from optimization. Both train and
validation contain supported and unsupported contexts. Current hard-pass counts
are 12/24 train, 8/12 validation, and 6/12 test. No model optimization was
performed before this split was finalized.

The current 22 failed cases include overlapping failure categories: 6
paid-exclusion requests, 3 closures, 3 cancellations, 3 early-arrival requests,
and 3 explicit named-item moves; remaining budget and walking selections still
need work. All nine weather-change cases now clear the unsupported-constraint gate
and pass their affected-item expectations. Those nine rows exercise the
deterministic parser/selection boundary; provider capability, disagreement,
target-date, and acceptance behavior are covered by focused service tests rather
than claimed by this selection-only report. A completed report exits with failure
when these cases fail.

A live judge and GEPA smoke optimization were blocked by the absent
`OPENAI_API_KEY`; zero paid model calls were made and no optimized prompt candidate
was produced or promoted. Unit tests exercised the official GEPA SDK with synthetic
model responses and tested that candidate instructions reach typed intent scoring.
These SDK checks do not establish model quality improvement.

## Verification of this implementation

The weather branch full repository gate (`sh tools/check-ci.sh all`) passed with a
dedicated local PostGIS database: 1,116 Python tests, a separate 9-test database
harness, JavaScript checks, workspace formatting, lint, type checking, tests, and
builds. It includes focused parser, invalidation, provider-fallback,
candidate-ordering, and acceptance tests.
Independent Luna max reviews passed canonical replanning, the MCP boundary,
evaluator integrity, and offline GEPA safeguards. Six canonical operations passed a
real MCP stdio round trip with fixture providers. The existing trip-generation
fixture suite passed 39 tests; this is not a new generation-prompt benchmark. No
live travel provider, paid judge, or paid GEPA optimization was verified.
