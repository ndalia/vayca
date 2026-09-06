# Durable approval decisions — 2026-09-06

## Contract and authority

Authenticated `POST /v1/approvals/{approval_id}/respond` persists an immutable
decision before returning HTTP 202 with `work_id` and `status_url`. Poll
`/v1/message-jobs/{work_id}` using the same tenant/user authentication. Responses
are private, `Cache-Control: no-store`; this endpoint does not authorize a channel
send. The original private event/message status link also retrieves the final
response under its existing response key.

All approval IDs in one graph preview share one decision job. Identical retries
return that job, even after completion; a conflicting answer/reason returns 409.
Only the requesting trip owner can answer. Current checkpoint tenant, user,
request and approval IDs must match; missing, legacy or replaced checkpoints are
not resumed. If the conversation has advanced to another preview, an old POST
retry can return 409; its previously issued job URL remains the result handle.

The inbox is the durable decision ledger. The existing Approval rows are resolved
by the graph, not prematurely when HTTP accepts the decision. The queued envelope
contains server-selected checkpoint identity and the bounded answer. A private
message cannot inject this internal job kind through its metadata.

## Recovery

The same owner-ordered inbox and outbox are reused, with no new schema or service.
The worker validates scope again, then resumes the saved interrupt with the
recorded answer or continues remaining checkpoint nodes without new input. A
completed checkpoint supplies its saved outcome. Approval recording remains
idempotent, including interruption between two approvals in one preview.

Succeeded executions are not repeated. An existing execution without durable
success returns `execution_requires_review`, never another provider call. Its
private outcome is `review` with an instruction to check the itinerary. This
also conservatively covers previously failed executions; explicit reconciliation
is required before any retry. We do not claim to know whether an uncertain
external action happened.

The Postgres skill guided short database-only transactions and scoped lookups.
Checkpoint behavior was checked against the installed runtime and
[LangGraph interrupt documentation](https://docs.langchain.com/oss/python/langgraph/interrupts).

## Verified

**162 Python tests pass**, plus focused Ruff/format, changed-doc Prettier and
`git diff --check`. Two pre-existing Starlette HTTP 422 deprecation warnings remain.

```sh
cd services/vayca-agent
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
```

`tests/integration/test_approval_inbox.py` uses real PostgreSQL application tables
and `AsyncPostgresSaver`, not an in-memory checkpointer. A seeded flight delay
creates two real pending actions. The test submits concurrent duplicate decisions,
denies peer/cross-tenant requests, and rejects an opposite answer through the
sibling approval ID. No execution occurs inline at acceptance.

Five cases recreate both the graph and saver connection after acceptance or actual
worker cancellation: partial approval recording, committed execution, simulated
provider acceptance without committed success, and committed reply. Exactly two
approval audit records remain; successful actions each execute once. The uncertain
case calls the simulated executor only once and returns review. The original and
final private replies are the only two outbox rows. No external sends occur.

The existing private-message and event handoff tests now consume the queued
approval response rather than expecting inline completion.

## Remaining gates

This is local source/test proof, not a live rollout. No live migration, API restart,
worker start, deployment, paid API call or recipient send was performed. Earlier
migrations through `0008`, matching workers/clients and backup/restore still need
approved rollout. Production already selects the Postgres saver, but deployment
configuration and restoration remain unverified.

Task 3 remains open for other uncheckpointed trip/conversation commands, media
backup/restore and operator reconciliation of unknown external outcomes. Native,
real-provider alert, screenshot-corpus and release gates remain under tasks 2–8.
