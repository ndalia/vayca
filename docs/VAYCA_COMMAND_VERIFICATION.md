# Source identity and plan decision recovery — 2026-09-06

## Implemented

Verified webhook delivery identity is now separate from source-message identity.
An inbox source key hashes the provider namespace, normalized provider, channel
and external message ID, with tenant and owner enforced in the unique database
constraint. A short transaction advisory lock serializes concurrent arrivals;
the original normalized body remains immutable. Changed bodies on replay cannot
replace an already accepted command.

Every accepted webhook receipt points to the same owned job. A tenant-composite
foreign key prevents cross-tenant receipt mappings; owner checks prevent
rebinding another user's receipt. Pending aliases finish together; aliases
received after completion inherit the terminal result without another run.
Repeated receipt processing preserves its first `processed_at` timestamp.
Photo aliases neither add batch members nor extend the quiet window.

Plan save, edit and discard decisions now queue their plain acknowledgement in
the same transaction as the canonical mutation/pending-choice update. The
existing outbox marks that inbox job `reply_queued` atomically. A crash after
this commit recovers the acknowledgement without rerunning the choice or
changing the plan revision again. An outbox failure rolls back the plan change
and leaves the pending choice available. Chat plan creation also uses its
proposal ID as the deterministic creation request ID. No external reservation
is modified.

The Postgres skill guided unique constraints, the tenant-composite foreign key
and short database-only locks. Existing inbox/outbox services were reused; no
new queue service, transport or model dependency was added.

## Verification

Passed: **145 Python tests**, focused Ruff/format checks and changed-document
Prettier checks. `git diff --check` passes. The existing Starlette HTTP 422
deprecation warning remains. Tests use fake channels and the disposable local
database, never live recipient sends or model/provider calls.

```sh
cd services/vayca-agent
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
```

`tests/integration/test_command_recovery.py` proves concurrent receipt aliases,
late aliases, immutable replay bodies, owner rejection and native cross-tenant
FK rejection. It checks photo membership/quiet-window dedupe. For plan add,
edit and discard it tests actual cancellation after the decision transaction,
fresh-worker completion, one outbox/send, unchanged revision/audit counts, and
rollback when acknowledgement enqueue fails.

Migration `0008_inbound_source_identity` is tested for empty-schema
downgrade/upgrade, legacy job/receipt backfill and refusal to merge ambiguous
duplicate source jobs. It refuses downgrade once source identities or receipt
mappings exist. No automatic deduplication of already-executed legacy commands
is attempted; an operator must review those outcomes first.

## Remaining work and rollout boundary

This closes source-message aliasing and the confirmed-plan decision gap, not
all command recovery. Other trip/intake/conversation mutations can still
commit before their reply is queued; interruption is conservatively reported
for review rather than automatically replayed. The subsequent
[private intake slice](VAYCA_PRIVATE_INTAKE_VERIFICATION.md) now queues private
messages and events with authenticated response retrieval and no external delivery
authority. [Approval decisions](VAYCA_APPROVAL_VERIFICATION.md) now queue and resume
from PostgreSQL checkpoints. Uncheckpointed commands and uncertain executions
still require review rather than blind replay.

No live migrations, API restarts, worker startup, cloud changes or sends were
performed. Migration `0008` is required with the earlier unapplied migrations
before a matching API/worker rollout. Obtain approval and verify backup/restore
before touching live trip data. Media recovery, uncertain delivery acceptance,
release checks, the screenshot corpus and native/live gates remain open under
the unchanged tasks 2–8 roadmap.
