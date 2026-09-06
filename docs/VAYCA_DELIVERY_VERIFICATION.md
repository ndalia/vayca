# Durable reply delivery — 2026-09-06

## Status and scope

Task 3 is **partially implemented, not release-complete**. Normal responses,
onboarding Flows, and linking confirmations now use a Postgres outbox instead
of process-local send deduplication. No live migration, worker, deployment,
account relinking, or external recipient send was performed.

The remaining task 3 work includes durable photo processing/batch membership,
atomic trip/plan mutations plus their reply intents,
private media recovery, and reconciliation for ambiguous provider acceptance.
Tasks 4–8 remain open; this document does not replace their acceptance criteria.
The subsequent [non-photo inbox slice](VAYCA_INBOX_VERIFICATION.md) adds durable
receipt processing and raises the combined Python suite to 124 passing tests.

## What is now durable

- Each intent has a tenant, optional owner (unlinked system replies have none),
  provider, immutable normalized message, and a stable source/owner/recipient
  deduplication key. Repeating a source cannot replace its original reply.
- Linking consumption, identity binding, redacted receipt and confirmation
  intent commit together. A restart after that commit can send the confirmation
  without consuming the challenge again or moving accounts.
- Onboarding Flow tokens and their reply intents also commit together. Replay
  keeps the original token and cannot reactivate it after consumption.
- A database lease excludes concurrent sends. No transaction remains open
  during provider I/O. A worker can drain due intents using a fresh process and
  connection factory. The API also attempts immediate delivery for responsiveness.
- Connection-establishment failures and HTTP 429 receive bounded exponential
  backoff, at most five attempts. Other HTTP 4xx failures are terminal (408 is
  ambiguous). Intents expire after 23 hours; no automatic paid template is sent.
- Timeouts after transmission, unexpected provider responses, HTTP 5xx/408,
  and expired sending leases become `unknown`, not automatically retried. This
  avoids a duplicate notification when provider acceptance cannot be disproved.
  It does **not** claim exactly-once delivery across an unacknowledged send.
- A successful send records provider acceptance and the provider message ID.
  Signed callbacks for the configured receiving business number distinguish
  acceptance, delivery, read, and failure. Early callbacks are retained before
  the send response and reconciled under a shared lock. Stale failure/sent
  notifications cannot erase proven delivery/read status.
- `/v1/telemetry` includes owner-scoped delivery summaries (ID, state, attempt
  count, update time, safe error code), never message text, phones or tokens.

Callback fields and ordering were checked against Meta's official
[status notification reference](https://www.postman.com/meta/whatsapp-business-platform/request/rgtfq23/message-status-update-notifications)
and [status object reference](https://www.postman.com/meta/whatsapp-business-platform/folder/fuaee8l/statuses-object).
No undocumented idempotency behavior is assumed for WhatsApp.

## Executable evidence

From `services/vayca-agent`:

```sh
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
PYTHONPATH=src .venv/bin/python -m scripts.run_delivery_worker --help
```

The PostgreSQL fixtures create/drop tables, so the test URL must remain the
disposable database, never the live trip database.

- Full Python suite: **119 passed**, with one existing Starlette HTTP 422
  deprecation warning. Ruff, changed-file formatting and `git diff --check` pass.
- `tests/integration/test_outbox.py` proves concurrent source deduplication,
  a single provider call under simultaneous dispatch, owner/tenant separation,
  immutable replay, callback-before-ack recovery, stale callback handling,
  connection retry/exhaustion, terminal errors, uncertain results, queued
  expiry, lost leases, and actual cancellation after a lease commit.
- The linking test simulates a stop after canonical commit, then a connection
  failure, then a fresh runtime/worker. One intent survives and is accepted
  once, without reusing the challenge or storing its plaintext token.
- The former graph-to-Meta unit test now runs with real disposable Postgres,
  the actual graph and adapter, and an HTTP fake. Recreating the coordinator
  and graph does not send a second reply.
- Signed HTTP tests reject unsigned status callbacks and callbacks for another
  business number. Telemetry tests prove another owner cannot see the row.
- Onboarding integration tests submit the original Flow after reply replay and
  reject it after consumption, even when the same reply is replayed again.
- Migration `0005_outbound_deliveries` upgrade/downgrade/upgrade is tested on
  an empty disposable table. Downgrade refuses to discard existing delivery
  evidence. No TypeScript/mobile source changed in this slice; native/device
  and deployed-origin verification remain separate roadmap gates.

## Rollout gate

After separately approved backup/restore checks and migrations `0003`–`0005`,
deploy matching source and run the tenant-scoped delivery worker alongside
the API. The command below is documentation, not an action performed here:

```sh
PYTHONPATH=src python -m scripts.run_delivery_worker --tenant-id YOUR_TENANT_UUID
```

`--once` drains one bounded page. Starting either mode can send pending replies;
obtain recipient-send/rollout authorization first. The worker uses the existing
service settings and prints only tenant IDs and aggregate outcomes. Deployment
secret-loader/readiness wiring remains task 4 work.

Do not reset an `unknown` intent to pending just to get a reply. First reconcile
its provider outcome through an approved operator workflow; provider message ID
may be absent if the response was lost. Automated correlation/reconciliation
for that case is still open. A read timeout or process crash is not proof that
Meta rejected the message.
