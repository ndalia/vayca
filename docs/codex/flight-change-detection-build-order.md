# Flight change detection: build order and execution contract

## Goal

Build a local, synthetic environment that proves the real VAYCA flight-change
path end to end:

```text
synthetic provider state
  -> canonical flight observation
  -> durable change decision
  -> tenant/consent-scoped alert
  -> durable outbox
  -> no-send delivery adapter
  -> delivery outcome
  -> bounded, user-approved replan
```

The user-visible outcome is one accurate, relevant alert when a monitored
flight meaningfully changes. The system must not alert on a polling timestamp,
duplicate the same state, leak across tenants, or claim a change when the
provider is unavailable.

The canonical implementation remains `services/vayca-agent`. The mobile app is
not part of the first change-detection proof, and the TypeScript demo API is
not an alternate source of itinerary truth.

## What already exists

- `workers/monitor.py` polls subscriptions and persists observations.
- `domain/providers.py` defines the `FlightObservation` contract.
- `providers/fake.py` supplies deterministic local flight observations.
- `services/flight_alerts.py` classifies relevant transitions and applies
  reminder consent.
- `services/outbox.py` provides durable, leased delivery and status handling.
- `scripts/run_monitor_worker.py` and `scripts/run_delivery_worker.py` expose
  the two worker processes.
- itinerary revisions, protected items, proposal acceptance, and undo already
  exist for the bounded replan step.

## Missing work, in build order

### 0. Local test environment

Build only the environment needed to exercise the canonical path:

1. Start a disposable PostGIS database and apply the existing Alembic schema.
2. Seed stable synthetic tenant, traveler, trip, WhatsApp conversation,
   channel identity, and monitored flight records.
3. Use a scripted fake provider whose observations can be advanced by the test
   or replay command.
4. Use a no-send delivery adapter that records attempted messages locally.
5. Run monitor, delivery, and assertions with no external credentials or paid
   provider calls.

Gate: a single local command can run a baseline -> changed -> repeated-state
sequence and report persisted observations, queued deliveries, and delivery
outcomes.

Run it with:

```sh
make flight-change-demo
```

The command uses `docker-compose.flight-test.yml`, applies the full Alembic
schema to a PostGIS database named `vayca_test`, and exits with the demo result.
The demo only accepts that database name and only uses `FakeFlightProvider` and
`ConsoleChannelAdapter`. The compose database is synthetic-only; remove its
named volume when a clean replay is needed.

### 1. One canonical flight-state comparison

Define the comparison boundary once and reuse it for polling and provider
events.

The state fingerprint includes user-relevant fields:

- flight identity and status;
- scheduled, estimated, and actual departure/arrival times;
- delay minutes;
- departure and arrival terminal and gate;
- baggage belt when supplied;
- cancellation and diversion flags;
- provider/source identity where it affects interpretation.

It excludes `observed_at`, `fetched_at`, and other retrieval timestamps. A
provider failure is a separate unavailable result, not a flight state.

Gate: same flight state at a later polling time is unchanged; each listed
user-relevant field can produce a changed state; unavailable produces no flight
alert.

### 2. Durable current state plus observation history

Keep the latest successfully observed state on the subscription and retain
change observations as history. Do not use a global unique fingerprint as the
definition of change: `A -> B -> A` is two real transitions.

The persistence transaction must:

1. lock the subscription;
2. compare the successful current state with the new successful state;
3. append the observation only when the state changes (or record an explicit
   provider-unavailable result without treating it as a change);
4. update the current-state snapshot;
5. queue the relevant alert in the same transaction.

Gate: replay is idempotent, `A -> B -> A` creates two transitions, and a
callback/process failure rolls back both the observation transition and its
outbox entry so a retry cannot lose the alert.

### 3. Worker ownership and replay safety

Make due-subscription work safe when a worker is restarted or two workers run at
once. The current slice claims each due subscription with a short-lived
Postgres lease, commits that claim before provider I/O, re-checks ownership
under lock before applying a result, and releases the claim only after the
callback completes inside the transaction. Provider I/O must remain outside
the database transaction. An expired lease fences the stale result and leaves
the subscription recoverable by the next worker.

Gate: concurrent polling produces at most one committed transition and one
alert for a state change; an expired claim is recoverable; a failed provider
poll advances no successful flight state.

### 4. Alert policy and outbox handoff

Keep alert relevance deterministic and conservative:

- cancellation or diversion;
- newly delayed or materially increased delay;
- gate or terminal change;
- other explicitly supported operational changes only when the old and new
  values are known.

Before queueing, enforce tenant ownership, authenticated owner, conversation
scope, and explicit reminder consent. Use a stable transition key so a retry
cannot create another delivery. The delivery worker remains responsible for
leasing, sending, retrying, and recording accepted/failed/unknown outcomes.

Gate: opted-in synthetic traveler receives one queued message per transition;
opted-out traveler receives none; a second notifier attempt does not duplicate
the outbox row; no-send mode never calls WhatsApp or another paid provider.

### 5. Synthetic regression harness

The harness must cover the full state machine, not just the comparator:

```text
baseline
  -> same state with new observed_at       = no change
  -> delay/gate/terminal/cancel/divert     = one relevant alert
  -> repeat changed state                  = no duplicate
  -> A -> B -> A                           = two transitions
  -> provider unavailable                  = observation health only
  -> restart/retry                         = recoverable and idempotent
  -> second tenant                         = no cross-tenant reads or sends
```

Gate: the harness fails on a lost alert, false alert, duplicate delivery,
tenant leak, consent violation, or paid-send attempt.

### 6. Execute the next product slice: controlled flight alert

#### 6a. Provider freshness (implemented)

Polling and provider pushes validate evidence under the subscription lock before
comparing material state. Use `last_updated` when supplied, otherwise `observed_at`;
`fetched_at` never refreshes old evidence. Reject evidence older than 15 minutes,
more than five minutes in the future, or earlier than the last accepted evidence.
These are conservative pilot limits, not a provider freshness guarantee.

Persist rejected snapshots as health observations (`provider_stale`,
`provider_future_timestamp`, or `provider_out_of_order`) with no successful-state
fingerprint. Preserve the last successful state and sequence and queue no alert.
Polling still advances its retry schedule and releases its claim. Rejected pushes
leave the polling schedule unchanged. Fresh evidence resumes normal comparison.
Providers without an upstream update time offer only observation-time freshness.

Gate: both entry paths reject each invalid time case without a state change or
callback, then accept a fresh change exactly once. The real-Postgres regression is
`test_monitor_rejects_stale_evidence_and_recovers`.

#### 6b. Traveler and trip relevance (implemented)

Before queueing, lock and revalidate the active subscription. For a trip-linked
subscription, require its user to still own that tenant's trip and its recorded
`trip_item_id` to identify a flight still in that trip with the same flight number.
Missing/malformed item links, moved/deleted flights, changed owners, different
flight numbers, and paused subscriptions suppress delivery. Locks are held through
the outbox commit so concurrent edits serialize with the decision.

Standalone subscriptions preserve the existing tenant/user/consent policy. This
pilot only alerts the subscribing owner; named passengers and shared-trip members
do not gain notification eligibility automatically. This is a queue-time check;
already queued messages are revalidated by stage 6d before a sending claim.

Gate: owned and standalone subscriptions queue exactly once; each invalid scope
queues no message or alert audit. Covered by the parametrized
`test_opted_in_flight_alert_is_outbox_idempotent` Postgres test.

#### 6c. Quiet hours and delay cooldown

Reuse the user's explicit `quiet_hours` preference (local start/end and IANA
timezone). All flight alerts wait until quiet hours end. Equal start/end disables
the quiet window; no preference means no quiet window. Invalid stored values fail
closed and roll back the transition for retry after correction.

Repeated delay alerts for one subscription are scheduled at least five minutes
apart. Gate, terminal, cancellation, and diversion alerts bypass this additional
cooldown but still respect quiet hours. Store availability on the existing durable
outbox row, keeping its original expiry (enqueue time plus 23 hours). Duplicate
transitions must not change the schedule. Alerts deferred beyond expiry are expired
by the outbox, never sent late.
This schedules individual transition messages; stage 6d suppresses messages whose
transition has since been superseded rather than sending a backlog of old states.

Gate: timezone/DST tests pass; real Postgres proves deferred messages are not
drained early, duplicate queue attempts preserve availability, and cancellation
bypasses the delay cooldown. No new queue service or database migration is needed.

#### 6d. Send-time freshness and relevance

Before every initial/retry sending claim, lock the subscription before the outbox
row (the monitor's lock order), then recheck active status, tenant/user, linked trip
ownership and flight item, current opt-in, and the recipient identity. Queue
metadata binds the subject, trip/item, fingerprint and state sequence. Both sequence
and fingerprint must still match, so an old A -> B -> A message cannot become valid
again just because the fingerprint recurs. Legacy intents without versioned evidence
fail closed.

Validate the latest canonical observation with the monitor's existing 15-minute
age and five-minute future-skew limits. Retrieval time does not refresh evidence;
a fresh observation of the same state can validate a delayed intent. Missing,
malformed, stale, future-dated, or superseded evidence produces a terminal `failed`
outbox row with a `FLIGHT_ALERT_*` reason, without an adapter call or new attempt.
Rejected intents are not automatically revived after a later refresh.

The sending claim is the authorization point. Changes committed before it are
revalidated; changes after a claim cannot recall an in-flight provider request.
No database transaction is held over network I/O. Normal non-flight replies retain
their existing behavior.

Gate: real Postgres/Console tests cover valid and refreshed evidence, revoked
consent (including retry), pause/deletion, owner/user/recipient/trip/item changes,
tenant mismatch, stale/future/invalid evidence, legacy intents, and A -> B -> A
suppression. Replay retains every transition record but sends only the current one.

#### 6e. Channel window eligibility

Flight alerts use free-form text only while a matching customer inbound WhatsApp
message is less than 24 hours old. The dispatch check reads inbound `Message`
evidence scoped to tenant, owner, channel identity and sender; it does not use
`Conversation.last_message_at`, which outbound messages can also advance. Missing,
future-dated, outbound, other-owner/recipient, and non-WhatsApp messages cannot open
the window. Check again on retries and after quiet-hour/cooldown deferral.

Outside that window, terminate the intent with
`FLIGHT_ALERT_WHATSAPP_TEMPLATE_REQUIRED` and no adapter attempt. The current
adapter has no approved-template support, so a supplied `whatsapp_template` marker
fails with `FLIGHT_ALERT_WHATSAPP_TEMPLATE_UNVERIFIED`; it is never silently sent as
text. This implements the safe eligibility gate, not template approval or delivery.
The rule follows [Meta's messaging documentation](https://www.postman.com/meta/whatsapp-business-platform/folder/fuaee8l/statuses-object).

Gate: the Postgres/Console matrix verifies the open window and rejects each invalid
source of window evidence, the 24-hour boundary, and unverified template metadata.
Ordinary conversational replies retain their existing outbox behavior.

#### 6f. Remaining pilot dependencies

Before out-of-window delivery, obtain a verified approved template and implement
its explicit adapter mapping and approval/status checks. Run the controlled
read-only provider pilot below before requesting authorization for external sends.
No live provider or external send is enabled by stages 6a–6e.

After the local harness passes, run one controlled provider-backed pilot
fixture. Keep the external provider read-only and keep delivery in a reviewable
or no-send mode until live credentials, recipient scope, and status callbacks
are separately verified.

The pilot success measure is not provider connectivity. It is:

```text
one monitored trip item
  -> one real normalized change
  -> one evidence-bound alert
  -> one durable audit/outbox record
  -> a visible delivery outcome
```

### 7. Connect alert to bounded replan

Only after change detection is trusted, attach the alert to the existing
revision-safe replan path:

1. load the affected trip and current revision by tenant and owner;
2. preserve protected/booked itinerary items;
3. generate a proposal grounded in the flight change and available evidence;
4. let the traveler accept, change, or dismiss it;
5. write the accepted result as the next durable itinerary revision;
6. support undo without mutating historical revisions.

No automatic booking, cancellation, payment, or message beyond the explicit
approved flow belongs in this step.

### 8. Native continuity and sharing

Expose the trusted alert and resulting revision in the native Today/Trip
surface, with explicit loading/error/unavailable states. Add durable recipient-
linked sharing and offline snapshots only after the canonical revision path is
stable. Do not build a web product as part of this slice.

### 9. External actions last

Booking, airline changes, payments, live location, social features, rankings,
and learned preference/SCG expansion remain deferred until the evidence,
approval, recovery, and audit gates above are green.

## Verification ledger

For every stage, report one of these states:

- `PASSED`: the command/test produced evidence in the real execution path;
- `IMPLEMENTED BUT UNVERIFIED`: code exists but an environment or gate is
  unavailable;
- `BLOCKED`: the same external blocker has been exhausted and needs a state
  change or user decision;
- `FAILED`: a check ran and found a defect.

The full completion gate is:

```text
focused regression tests
  + disposable Postgres integration tests
  + tools/check-ci.sh all with a dedicated TEST_DATABASE_URL
  + independent falsification/review
  + no unrelated diff or credential/raw-media changes
```

Current slice status: stages 0–5 are `PASSED` on an isolated local PostgreSQL
17 cluster, including the runnable demo, expiring-lease callback fencing, the
complete delay/cancel/divert matrix, second-tenant isolation and consent
checks, and the full agent gate. The workspace gate also passed under Node 24
and pnpm 12.0.0. Live provider reads, WhatsApp delivery/status callbacks,
native device inspection, and the bounded replan connection remain
`IMPLEMENTED BUT UNVERIFIED` or future gates; they have not been substituted
with mocks and are not claimed as complete here.
