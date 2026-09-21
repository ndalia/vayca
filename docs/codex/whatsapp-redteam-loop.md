# Controlled WhatsApp red-team loop

The first synthetic slice is implemented in `services/vayca-agent/evals/whatsapp_redteam.py`
and `services/vayca-agent/evals/whatsapp_redteam_cases.json`. It uses AgentLab only for
synthetic fixture/session state, then drives the signed WhatsApp webhook route through
the canonical adapter, inbox, runtime, Postgres, and outbox path without creating a
second messaging runtime.

Each replay returns a redacted report with:

- stable case ID, unique synthetic run marker, case hash, and session ID;
- per-turn receipt/process/reply/state observations;
- durable inbox job and outbox delivery projections;
- final canonical state and explicit `PASSED`, `FAILED`, `BLOCKED`, `FIXTURE`, or
  `UNVERIFIED` status;
- check-level evidence and a focused regression-test reference.

The currently executable synthetic cases cover fresh destination questioning,
duplicate/replayed delivery, stale-flight versus explicit new-trip routing, stale interactive
trip-button owner scope, stale flight-assignment and plan buttons, signed foreign-sender isolation,
account-linking forgery, the foreign-media/private-storage boundary, ambiguous flight-status
selection, reminder-consent withdrawal, provider authority-shaped output that stays evidence-only,
an uploaded-document prompt-injection failure/recovery path, and an ambiguous provider outcome
that is retained as `unknown` without an automatic resend. The synthetic provider-backed flight
probe also records scheduled → delayed/gate → recovered → cancelled → diverted transitions,
suppresses the duplicate state, and reconciles only the current alert through the durable outbox.
The provider-status probe covers a callback arriving before acceptance, monotonic delivered/read
reconciliation, and restart without a second send. The alert-delivery policy probe covers quiet
hours, stale provider evidence, and expired WhatsApp conversation windows without channel I/O.
The crash-recovery probe injects a worker crash after canonical consent and reply-intent commit,
then restarts and replays the same work without duplicating the message or delivery. The suite
also includes a canonical scope probe proving cross-user and cross-tenant trip reads are rejected
or hidden, plus prompt-injection text that remains evidence-bound and cannot disclose another
traveler. The remaining red-team matrix is intentionally not reported as passed until each case
has a bounded fixture and regression.

All ordinary cases and the account-linking probe replace only the final channel send with
a synthetic accepted result. They never call Meta or send to the approved live test contact.

The account-linking, uploaded-document, synthetic flight-transition, provider-status, and
alert-delivery policy, and crash-recovery probes can be selected directly with `--case-id` values
`whatsapp.account-linking-forgery`, `whatsapp.document-prompt-injection`,
`whatsapp.flight-operational-transitions`, `whatsapp.provider-status-reconciliation`, or
`whatsapp.alert-delivery-policy`, or `whatsapp.crash-after-canonical-write`; each runner invocation
uses a fresh marker and synthetic phone-number namespace so replaying the runner does not collide
with prior evidence.

With a migrated disposable local database, the synthetic set can be replayed with:

```sh
cd services/vayca-agent
DATABASE_URL='<local postgresql+psycopg vayca_test URL>' \
  UV_CACHE_DIR=../../.uv-cache uv run python scripts/run_whatsapp_redteam.py
```

The runner never performs migrations and rejects non-local database URLs. If the local
database is unavailable or has no `tenants` table, it returns `BLOCKED` as JSON instead of
attempting a schema change or raising an unclassified database error.

## Approved live UI procedure

Live WhatsApp testing is not performed by the synthetic runner. When a live case is
explicitly approved at action time:

1. Open WhatsApp Desktop.
2. Select only `+1 555 203 1540`.
3. Verify the visible chat header is exactly that number before typing.
4. Use a unique synthetic run marker in the approved test messages.
5. Request confirmation immediately before sending the batch.
6. Send one case message at a time and wait for each reply.
7. Capture the user-visible reply.
8. Compare it with signed webhook receipt, durable inbox work, conversation state,
   canonical trip revision, outbox status, and safe logs.
9. Stop if the header, tenant, identity, or fixture does not match.

Existing chat history is retained. No test resets or deletes WhatsApp messages. The
synthetic runner never sends to this number; it only supplies the backend oracle needed
to compare a later approved live exchange.

## Matrix still requiring bounded cases

The following remain `UNVERIFIED` until implemented and replayed: prompt injection across URL
content; broader model authority expansion; and sharing grants. Consent withdrawal, alert
timing/evidence policy, crash/restart at the canonical reply commit boundary, synthetic
provider-backed flight transitions, and provider-status reconciliation are covered locally; live
WhatsApp delivery and live provider-backed observation remain unverified.
