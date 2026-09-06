# Durable non-photo inbox — 2026-09-06

## Status

This document records the non-photo inbox slice, **not full task 3 closure**.
Signed webhook inputs commit a receipt and normalized queued job before
returning. The subsequent [photo slice](VAYCA_PHOTO_VERIFICATION.md) also makes
verified channel photo batches durable. The subsequent
[private intake slice](VAYCA_PRIVATE_INTAKE_VERIFICATION.md) adds queued private
messages with authenticated response retrieval.
No live migration, worker, provider/model invocation or recipient send was
performed during implementation.

## Implemented boundary

- `InboundWork` retains tenant, resolved owner, immutable normalized envelope,
  provider delivery ID, thread, processing stage, claim, lease, attempt count and
  safe outcome. Receipt deduplication no longer means “processing completed.”
- Repeated deliveries reuse the original job and cannot replace its body or
  owner. A pre-migration receipt with no job is reported for review, not blindly
  replayed. Sender resolution still never adopts the configured bootstrap user.
- The HTTP response distinguishes `queued` from `processed`. The webhook
  request does not run the non-photo graph or send its response.
- Workers process one active job per owner, in receipt order. Eligible-head
  queries prevent one busy owner's backlog from starving another owner.
  Indexed owner/due queries, transaction-scoped try-locks and `SKIP LOCKED`
  follow the Postgres best-practices skill. Claims do not hold a transaction
  over model or provider I/O.
- A server-only task context fences coordinator transactions with the work's
  tenant, owner, claim and lease. A cancelled/stale worker cannot acquire a new
  canonical-write transaction after another worker finalizes its job.
- An outbox intent and the inbox `reply_queued` stage commit together. A crash
  after reply enqueue recovers as complete without rerunning the command or
  creating another reply.
- Failures before action processing retry with backoff, at most three claims.
  Exhaustion produces one durable failure notice. Interruption after a possible
  mutation produces a review notice instead of automatically repeating the
  mutation. This is deliberately conservative, not a claim that all plan
  commands are already idempotent.
- Owner-scoped telemetry now includes inbox stage, state, attempt count, time
  and safe error code. It excludes the saved text, recipient and credentials.

## Verification

From `services/vayca-agent`, using only the disposable database:

```sh
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
PYTHONPATH=src .venv/bin/python -m scripts.run_inbox_worker --help
```

- Full Python suite: **124 passed**, with the existing Starlette HTTP 422
  deprecation warning. Focused Ruff/format and `git diff --check` pass.
- `tests/integration/test_inbox.py` sends an HMAC-signed HTTP message twice,
  verifies no message processing/send happened in the request, then uses a
  fresh runtime/connection factory to produce exactly one greeting reply.
- Concurrency tests verify one owner's active job blocks its later job while
  another owner's eligible job progresses, even with a one-job poll limit.
  Wrong-tenant lookup fails; replay body changes are ignored; telemetry remains
  owner-scoped and free of recipient data.
- A preparation failure retries safely; repeated preparation failure stops
  after three claims. Actual cancellation after a reply commit is finalized by
  a fresh worker without resending. Actual cancellation after a committed
  mutation does not repeat the mutation and produces one review intent.
- A stale claim fails the coordinator unit-of-work guard. Context is reset
  after cancellation. Migration upgrade/downgrade/upgrade is tested on an empty
  disposable table; downgrade refuses to discard existing inbox evidence.
- The new signed HTTP test verifies the actual production runtime path. Legacy
  in-memory runtime seams remain useful for unit tests, but are not used as
  proof of durable inbox behavior.

## Rollout and remaining work

Migration `0006_inbound_work` is additive and has **not** been applied to live
trip data. After an approved backup/restore test and migrations, deploy the
matching API and worker together. The worker below can invoke configured models,
providers, and send replies; it was not started here:

```sh
PYTHONPATH=src python -m scripts.run_inbox_worker --tenant-id YOUR_TENANT_UUID
```

It drains inbox work and the reply outbox. `--once` processes one bounded poll.
The existing delivery-only worker can also run; outbox claims prevent parallel
sends. Do not restart the API onto this schema-dependent source without the
approved migration and worker rollout.

Photo membership, private capture/extraction checkpoints, pending-leg
reconciliation, and atomic batch-summary intents are now covered by the photo
verification document. Still open: fully idempotent trip/plan command mutations,
ambiguous provider-acceptance reconciliation, real media backup/restore,
deployment/readiness/secret-loader proof and the native/live roadmap gates.
Tasks 4–8 and the full goal remain active.

The subsequent [command recovery slice](VAYCA_COMMAND_VERIFICATION.md) adds
owned source-message uniqueness, receipt aliases and atomic plan-decision
acknowledgements. It requires the additional, unapplied migration `0008`.
