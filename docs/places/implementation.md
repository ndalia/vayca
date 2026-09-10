# Places knowledge base implementation

## Audit and scope

The production travel agent is `services/vayca-agent`: FastAPI, SQLAlchemy, Alembic,
PostgreSQL, an asynchronous coordinator, and durable jobs. The separate Expo/Fastify
mobile reconstruction stack remains unchanged. No new web surface is required.

Existing reusable systems:

- `db/models.py`: tenant-owned canonical `places`, `place_external_identities`,
  provenance-bearing `place_evidence`, versioned `place_scores`, recommendation
  request/candidate/feedback tables, extensible preferences and social graph records.
- `recommendation/`: provider-neutral candidates, identity matching, ranking policies,
  freshness, route/geographic features, provider budgets and provider adapters.
- `services/plans.py` and `api/itinerary.py`: owned-trip checks, expiring bearer grants,
  approved itinerary writes and itinerary reads.
- `services/social.py`: authorized social relationships and durable domain events.
- `services/recommendations.py`, `services/sightseeing.py`: current discovery and day
  drafts. Existing Google-backed discovery is not a cold open corpus.
- `tools/check-ci.sh`: frozen dependency, style, unit, PostgreSQL integration, workspace
  type/build and contract checks. `.githooks/pre-push` remains enabled.

Architectural conflicts resolved before implementation:

1. Canonical places and external-ID uniqueness are tenant-scoped today. Preserve
   `unique(tenant_id, provider, provider_place_id)` rather than silently combining
   private user places into a global namespace. UUIDs remain provider-independent.
   Cross-tenant public identity federation is a later, explicit migration.
2. Existing agent tables live in Alembic, not the mobile Drizzle schema. Extend the
   actual agent runtime rather than create an unconnected duplicate database.
3. Plain PostgreSQL is configured locally and in CI. Spatial retrieval requires
   PostGIS and an index; do not disguise application distance loops as spatial SQL.
4. Google content is not automatically durable just because it has a TTL. The new
   fact boundary distinguishes permissible durable observations from request-only
   enrichment. No bulk Google ingestion or live paid calls during tests.
5. The requested ranking/interaction foundation supersedes the older blanket ban
   on rankings/likes for this backend scope; this does not add a social-feed UI or
   transaction integrations.

## Implementation plan

1. Extend canonical storage and add FSQ Parquet/delta access with bounded hot
   materialization; verify identity stability, provenance and geographic queries.
2. Add typed deterministic opening-hours, monetary estimates, budget and itinerary
   constraints; verify overnight/exception schedules, unknown costs and replanning.
3. Connect local retrieval, configurable feature ranking, optional field-level
   enrichment and durable authorized outcomes; verify ranking changes from Vayca
   evidence and bounded provider usage.
4. Expose the slice through the existing authenticated agent boundary, provide the
   San Francisco demonstration, document operational commands and run the full gate.

## Provider references and review boundary

Reviewed against official documentation during implementation:

- [FSQ Open Source Places](https://docs.foursquare.com/data-products/docs/fsq-places-open-source)
- [FSQ schema and delta actions](https://docs.foursquare.com/data-products/docs/places-os-data-schema)
- [FSQ corpus access](https://docs.foursquare.com/data-products/docs/access-fsq-os-places)
- [Google Places storage and attribution policy](https://developers.google.com/maps/documentation/places/web-service/policies)
- [PostGIS ST_DWithin](https://postgis.net/docs/ST_DWithin.html)

FSQ release paths must be supplied by configuration, with an explicit manifest license
attestation (`name`, HTTP(S) `url`, and `attribution`) and release provenance retained.
The service rejects a manifest without that metadata before reading Parquet. Validate
the actual release's rights and schema before importing it. Google permits retaining place IDs but does not grant blanket permission to cache
all other fields. Deployment owners must review their applicable contract, EEA terms,
public terms/privacy policy and attribution presentation before enabling Google for a
user-facing surface. Provider estimates are configuration, not billing guarantees.
