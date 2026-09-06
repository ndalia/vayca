# Source identity and conversation command recovery — 2026-09-06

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

## Conversation acknowledgements

The plan-decision acknowledgement helper now lives in the existing outbox service
and is also used for explicit memory changes/deletion, memory save/reject choices,
home-airport answers, reminder opt-out, valid onboarding Flow submissions and
feedback. Each terminal command commits its state and reply intent together.
No provider call occurs inside that transaction.

Greetings now commit their home-question state and reply together. WhatsApp Flow
greetings reuse one invitation/token enqueue helper for intake and delivery: its
token and exact form message commit together, and replay cannot replace or
reactivate a consumed token. Flow greetings no longer mark an unseen plain-text
home question as asked. Private-app greetings remain plain text even when a
WhatsApp Flow is configured. The Postgres skill guided the shared, short
database-only transaction; no additional recovery schema was needed.

Model-generated memory suggestions and plan proposals now commit their pending
choice alongside its exact Save/Discard buttons. Plan clarification and initial
recommendation-interest questions commit alongside their conversation context.
Trip-selection clarification keeps the existing owned trip choices. Recovery
returns the saved prompt without regenerating its ID or calling a model again.
Only supported WhatsApp/private responses include these interactive choices.

An acknowledgement failure rolls back these command writes, while the durable
inbox retains an actionable review outcome. This does not make every multi-step
conversation flow replayable; the remaining boundaries are listed below.

## Photo assignment recovery

New-trip, existing-trip and date answers now pin the owned source photo, attachment
and segment, extraction and selected trip in the existing Postgres inbox. The
assignment result commits with the canonical trip/item mutation and source receipt.
A restarted worker resumes that exact decision instead of consuming the next
pending photo. Current source and selected-trip ownership are checked before writes.

Follow-up questions still use the remaining pending photo. The home-airport question
is marked asked only when it is displayed, and its source-bound prompt survives a
restart before reply enqueue. No schema, queue or provider dependency was added.

## Verification

Passed: **211 Python tests**, focused Ruff/format checks and changed-document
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

`tests/integration/test_conversation_recovery.py` adds 30 real-Postgres cases:
15 commands, each tested with worker cancellation after the state/reply commit
and with injected acknowledgement failure. Commands cover explicit seat memory,
forget-home, stop reminders, Flow submission, feedback, memory accept/reject,
learned memory review, plan review/clarification, recommendation preferences and
trip clarification, plain WhatsApp greetings, Flow greetings and private greetings.
The tests verify unchanged peer data, exact rollback,
stable pending IDs/buttons and audit records, one fake channel send where
appropriate, and no repeated model call after a fresh worker takes over. Model
responses are explicit local stubs; no live AI/provider service is invoked.

`tests/integration/test_assignment_recovery.py` adds 19 real-Postgres cases for
new-trip, existing-trip and date decisions. Faults cover cancellation after pinning,
canonical writes, follow-up construction and reply enqueue; ordinary retryable
failure; transaction rollback; and selected-trip ownership loss. Fresh workers
preserve the next pending photo, committed timestamps/audits, peer data and one
reply. Receipt aliases cannot repeat the assignment. A subsequent explicit decision
handles the next photo and preserves the home prompt across another restart.

Migration `0008_inbound_source_identity` is tested for empty-schema
downgrade/upgrade, legacy job/receipt backfill and refusal to merge ambiguous
duplicate source jobs. It refuses downgrade once source identities or receipt
mappings exist. No automatic deduplication of already-executed legacy commands
is attempted; an operator must review those outcomes first.

## Remaining work and rollout boundary

This closes source-message aliasing, confirmed-plan decisions and the terminal
conversation writes/prompts and photo assignment listed above, not all command
recovery. Active-trip selection, interest-answer
continuations and recommendation-result/editor-grant flows still have writes
before their final reply. Those multi-step paths retain conservative interruption
review rather than automatic replay. The subsequent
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
