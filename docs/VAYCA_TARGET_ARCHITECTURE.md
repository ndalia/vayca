# VAYCA target architecture

Audit date: 2026-09-06. Baseline: `cf449d0c1d17f1d7628033faf7eb82f596aa745d`. Proposal, not an implemented migration. See [product audit](VAYCA_PRODUCT_AUDIT.md), [security plan](VAYCA_SECURITY_PLAN.md), and [sequential work](VAYCA_NEXT_ACTIONS.md).

## Decision: one travel brain, not two products sharing a logo

Use the existing Python/Postgres active-trip service as the canonical backend for the WhatsApp-first pilot. Keep its domain services, provider adapters, SQLAlchemy repositories, and bounded LangGraph workflow. Do not rewrite them into TypeScript or introduce another agent framework.

The native Expo application remains the long-term owned experience. Its camera-roll discovery is useful, but its Fastify `DemoStore` is not a second production system of record. Connect native screens to the canonical service incrementally behind authenticated contracts; retire the demo persistence path only after export/reconciliation and native acceptance tests. Preserve useful TypeScript photo-clustering logic as a client-side suggestion generator, never as a second authority for confirmed trip facts.

There is no need for a full web product. Retain the small, trip-scoped itinerary editor for WhatsApp users. Keep `marketing/` isolated from private APIs and credentials. Freeze discovery/follow/social-feed work until the active-trip loop is trusted.

## Target runtime

```text
Traveler
  ├─ WhatsApp / Meta adapter [exists; identity and delivery need hardening]
  ├─ Expo native [exists; canonical API connection missing]
  └─ Private itinerary link [exists; expiring edit capability]
              │
       Verified identity + channel/conversation binding [partial]
              │
       Durable inbox / job claim [receipt exists; recovery missing]
              │
       Context resolver → intent router [partial]
              │
       Tenant/user/trip-scoped context pack [partial]
              │
       Existing application coordinator + bounded graph [exists]
          ├─ Deterministic trip/time/constraint services [partial]
          ├─ Structured model proposals [exists for selected tasks]
          └─ Read tools: flights / weather / sourced places [partial]
              │
       Policy + validation + revision check [partial]
              │
       Postgres transaction: canonical trip + change + outbox [partial]
              │
       Worker: scheduled observation → material change → recipient policy
              │
       Notification outbox → Meta → delivery receipt [missing complete loop]

Private object storage ← owned attachment records → evidence/context pack
Structured, redacted run telemetry surrounds each boundary
```

This is one modular application with an API process and a worker process, not microservices. Start with Postgres-backed job leases/outbox because Postgres is already required. Add a managed queue only when measured throughput or operational constraints justify it. Never use a request-process timer as the durable scheduler.

## Boundaries and responsibilities

| Layer               | Keep                                                          | Change / enforce                                                                                                                       |
| ------------------- | ------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Identity            | ChannelIdentity, user/tenant records, expiring editor grants  | Verified principal; no caller UUID authority; authenticated account linking; namespace checkpoint by authorized conversation           |
| Conversation        | Normalized IncomingEnvelope and channel adapters              | One conversation ID owned by principal, selected-trip hint with revision, one batch outcome; recipient derived server-side             |
| Context             | Trip selection, SQL evidence retrieval, explicit preferences  | Small pack: selected trip, relevant items, confirmed preferences, relevant evidence excerpts, fresh observations; no entire DB/history |
| Reasoning           | Structured extraction, plan proposal, preference proposal     | Propose only; input marked untrusted; schemas and evidence checks outside model; model cannot grant itself permission                  |
| Deterministic rules | Time validation, dependencies, impact analysis, policy engine | Flight occurrence identity, DST/date inference, fixed/movable constraints, revisions, dedupe, freshness, quiet hours, cost admission   |
| Tools               | Existing flight/weather/provider seams                        | One canonical tool-result envelope; bounded retries; provenance; no fake provider in real-user mode; explicit unavailable result       |
| State               | SQLAlchemy/Postgres records                                   | All successful edits transactionally update the same trip revision; chat/editor must reread canonical state                            |
| Jobs                | MonitoringSubscription and WebhookEvent                       | Lease/attempt/status/retry-after fields; durable attachment batches; retry unfinished receipts; recover after restart                  |
| Notifications       | Existing channel send adapters                                | Durable outbox and status receipts; relevance/consent/window policy separate from disruption reasoning                                 |
| Memory              | Confirmed Preference + evidence references                    | Expiry/correction/deletion; no inferred sensitive attributes; no model training on user history by default                             |
| Operations          | AuditLog and telemetry allowlist                              | Agent-run/tool timings, model/prompt versions, tokens/cost, delivery lag, queue age; redacted structured logger                        |

## Domain: extend existing records, do not add twenty empty tables

The current durable schema already includes `Tenant`, `User`, `ChannelIdentity`, `Conversation`, `Message`, `Trip`, `TripMember`, `TripTraveler`, `TripItem`, `TripItemTraveler`, `TripDependency`, `Preference`, `TravelPolicy`, `WebhookEvent`, `ExternalEvent`, `ProposedAction`, `Approval`, `ExecutionRecord`, `AuditLog`, `MonitoringSubscription`, and `MonitoringObservation` (`services/vayca-agent/src/vayca_agent/db/models.py:104–778`). Retain these.

```text
Tenant → User → ChannelIdentity → Conversation → Message → owned Attachment/Evidence
           ├─ Preference
           └─ Trip ← TripMember (invited, accepted, revoked; future sharing)
                 ├─ TripTraveler ↔ TripItemTraveler ↔ TripItem
                 ├─ TripDependency (item → item, buffer)
                 ├─ versioned Change / ProposedAction → Approval → ExecutionRecord
                 └─ MonitoringSubscription → Observation → Alert → Notification
```

| Requested concept                              | Current representation                                                | Minimum evolution                                                                                                                                                     |
| ---------------------------------------------- | --------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| User vs traveler                               | User and TripTraveler already separate                                | Keep: a named passenger need not be an app user; do not create an account from a name                                                                                 |
| TripMember                                     | Table exists; normal trip queries owner-only                          | Add accepted membership checks in a single access helper when shared editing ships; never loosen owner checks ad hoc                                                  |
| Flight / FlightSegment                         | Flight-kind TripItem plus metadata                                    | One item per dated operating segment; validated airline/number/airports/departure-date/operating-code fields; separate booking identity from shared flight occurrence |
| HotelStay / Reservation / Activity / Transport | Typed TripItem kind with general times/location                       | Use typed payload schemas, not separate tables yet; add specialized table only for repeated query/constraint needs                                                    |
| ItineraryItem                                  | TripItem                                                              | Distinguish booked, planned, idea, cancelled; fixed/movable/unknown; participants; location reference; item and trip revisions                                        |
| Location                                       | Free text and metadata; external map links                            | Add normalized place ID/coordinates/address/timezone and source only after lookup; preserve user text when unresolved                                                 |
| Confirmation                                   | Confirmation code + message/extraction evidence                       | Owned attachment/evidence record with content hash, source ID, extraction version, field provenance; redact booking codes in general summaries                        |
| Alert / Notification                           | Events, audit logs, channel sends; no complete durable delivery model | Add persistent alert state and outbox delivery attempts; keep observation fact separate from user-facing interpretation                                               |
| ExternalAccount                                | ChannelIdentity covers messaging, no general OAuth integration        | Defer until email/calendar OAuth ships; encrypted refresh tokens, minimal scopes, disconnect lifecycle then                                                           |
| ToolExecution / AgentRun                       | Audit events and execution records partially cover                    | Begin with typed run/tool audit records; separate indexed table only if volume/query needs demand it                                                                  |

### Time and evidence contract

For every time-sensitive field retain `value`, `source_id`, `observed_at` when the source provides it, `retrieved_at`, and `verification_state` (confirmed / inferred / conflicting / unknown). Confidence scores must not masquerade as calibrated probabilities.

Store aware UTC instants plus the original local date/time and IANA zone. Render human labels such as “6:15 PM PDT · Seattle”; abbreviations are presentation, never the storage key. Departure and arrival can have different zones. Missing dates may be inferred from a connection only when route continuity and feasible elapsed time give one defensible result; store the inference and ask if multiple dates/trips fit. Test overnight flights, date-line crossings and ambiguous/nonexistent DST clocks. Do not fill unknown dates with today's date.

Separate scheduled, estimated, actual and user-planned times. A provider update must not overwrite a booking's original schedule or move dinner silently. Last verified is not the same as last edited.

## One-message plan changes

1. Resolve selected trip from route/date/participants and recent conversation; ask a compact question only when two candidates remain credible.
2. Retrieve the affected day, nearby fixed bookings, travel-time evidence and explicit preferences.
3. A model may propose a small change set. Deterministic code checks participants, chronology, timezone, travel buffers, fixed items, availability uncertainty and expected revision.
4. Show “Keep lunch; move the museum to 3 PM; drop the extra walk.” Confirm meaningful changes; direct unambiguous edits can follow the user's explicit instruction.
5. Apply atomically with an idempotency key; retain before/after and support undo of Vayca-owned plan changes. External reservations remain unchanged unless a future approved booking tool actually succeeds.
6. Refresh the same itinerary identity and notify only affected opted-in members.

Do not introduce a generic optimization engine yet. A single-day, bounded proposal with fixed reservations protected is the first useful replan.

## Deployment decision

For local tests: API + worker + Postgres + durable private disk, with the existing narrow webhook/editor proxy and temporary HTTPS tunnel. A sleeping laptop is not an always-on travel monitor. Expose neither generic `/v1` routes nor databases through the tunnel. No hosting changes are performed by this audit.

For an unattended pilot: deploy the same two container roles with managed Postgres, private object storage, TLS and secret injection. Choose one hosting path after the deployment smoke test; a managed container platform is sufficient. A continuously running scheduler needs a supported worker lifecycle or scheduled job invocation, not an assumed forever-running serverless request. Do not operate the TypeScript Cloud Run and Python GKE stacks as two canonical backends. Do not adopt Kubernetes solely because manifests exist.

Before using the existing GKE path, fix monitor/migration `command` overrides bypassing the secret-loader entrypoint and the public port-80 service (`infra/kubernetes/base/monitor-deployment.yaml:27`, `migration-job.yaml:22`, `agent-service.yaml:9`; `services/vayca-agent/docker/entrypoint.sh:15–23`). Mounted secrets are not proof consumers use them. Persist attachment objects outside ephemeral containers.

## Incremental migration and rollback

1. Inventory actual retained data and authenticated identities; do not assume demo records are disposable. Export with counts/hashes to private storage before changing persistence.
2. Close auth/public-projection issues in both runtimes immediately. Disable unsafe publication until the projection contract passes.
3. Extend Python schema through reviewed migrations; add nullable fields first, backfill deterministically, validate, then constrain. Test against a disposable DB and prove backup restore before applying to real data.
4. Create explicit legacy-to-canonical ID mappings: TS IDs are prefixed strings, Python IDs are UUIDs. Never strip prefixes and hope they match. Bind the same human through verified account linking, not email/name resemblance.
5. Pilot canonical reads for one native trip, then writes. Compare item counts, times, provenance, membership and revisions. Keep a per-flow rollback switch but do not dual-write business truth.
6. Migrate photo-derived evidence as suggestions linked to the same trip; retain original source authority. Publish only sanitized snapshots.
7. Retire demo endpoints only after all native consumers and tests move. Preserve shared domain tests and remove obsolete infrastructure in a separate, reviewed cleanup.

## Deliberately deferred

No vector database, graph database, Kafka, agent swarm, generic workflow designer, new public web app, payment vault, automatic booking, live location tracking, or social ranking. PostgreSQL lexical evidence retrieval already exists (`db/repositories.py:542–580`). Add embeddings only if a measured retrieval evaluation shows lexical + structured trip filters miss important answers; authorization must happen before retrieval, not after generation.
