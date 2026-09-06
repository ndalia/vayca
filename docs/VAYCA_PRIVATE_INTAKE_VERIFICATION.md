# Durable private messages — 2026-09-06

## Contract

Authenticated `POST /v1/messages` now persists a job before returning, rather
than running the message inline. The initial response is HTTP 202:

```json
{
  "status": "queued",
  "work_id": "<job UUID>",
  "delivery": "private",
  "status_url": "/v1/message-jobs/<job UUID>"
}
```

`Location` repeats the status URL. POST and GET use `Cache-Control: no-store`.
Poll the status URL with the same authenticated tenant/user scope. It returns
processing status, safe error code, pending owned approval IDs and a `response`
containing text, choices and an optional itinerary action. `response` is null
until available. A photo job waits for the durable batch summary, not just the
individual extraction. Permanent failures also have retrievable responses.
Pending retries remain pending rather than appearing as terminal failures.
`approvals` contains owner-scoped action previews: ID, action type, title,
description, rationale, estimated cost and currency. Raw action parameters,
checkpoint state and internal payloads are not exposed.

Send a stable `external_message_id` when retrying the same request. The original
body remains immutable; use a new ID for new text/actions. IDs are namespaced
by authenticated owner before reaching provider-wide message uniqueness.
Completed replays return HTTP 200 with the same handle. Supply a stable thread
ID for separate conversations; the default private thread is `private`.

Body-supplied tenant/user identity remains non-authoritative. Phone, recipient,
channel, provider, transport metadata and embedded payload fields do not grant
delivery authority: the service normalizes private messages to APP/private-api
and the authenticated owner. Only trip, owned private-conversation and
interactive-choice references are retained as context. Private conversations
must match the supplied thread. Attachments require already-owned attachment
IDs; arbitrary URLs, storage keys and provider media IDs are rejected.

## Durable delivery boundary

The existing inbox processes messages with leases, owner ordering and source
deduplication. Private text/photo/plan replies use the existing outbox as
database response storage. They are committed as locally accepted with zero
transport attempts and exposed as `available`, not provider-delivered/read.
Even if processing attempts an external recipient/provider, the active private
job forces its response back to its authenticated owner and private storage.
No additional channel adapter or queue service was introduced.

Plan choices can be retrieved and submitted through `interactive_reply_id`.
Confirmed decisions retain their existing atomic mutation/acknowledgement
behavior. Graph approval prompts use a distinct key from final responses so
the existing authenticated approval endpoint can produce a new retrievable
result. Returned approval references are checked against owned trips. This is
response-storage integration, not a claim that approval-resume execution is
already fully restart-safe.

## Verification

Passed: **151 Python tests**, focused Ruff/format, changed-document Prettier,
and `git diff --check`. Two instances of the existing Starlette HTTP 422
deprecation warning remain. Tests use the disposable local PostgreSQL database
and fake providers; no live transport/model calls were made.

```sh
cd services/vayca-agent
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
```

`tests/integration/test_private_intake.py` covers real authenticated HTTP
receipt/retrieval, owner/tenant denial, hostile body metadata, identical IDs for
different owners, actual cancellation after a reply commit, fresh-worker
recovery, photo-summary waiting, rejection of foreign/raw media, permanent
failure retrieval and active attempts to route a private reply externally.
It also verifies seeded plan options → actual confirmation → canonical plan,
and owned approval retrieval/final response through the HTTP approval route
using a stub graph. The existing native graph suite remains separate evidence.

The Postgres skill guided scoped primary/unique-index lookups and short
transactions; no provider I/O is held inside a database lock. Existing private
media and graph-isolation tests now exercise queued processing rather than
assuming inline completion.

## Remaining gates

No new schema migration is added here; the unapplied migrations through `0008`
and matching API/worker still require approved rollout and backup/restore.
No live restart, worker startup, deployment or recipient send was performed.
API clients must consume the queued/polling contract before rollout. No native
or separate web UI was added, and native/device QA remains unverified.

Task 3 remains open for other trip/conversation mutation gaps, event intake,
approval-resume recovery, media backup/restore and uncertain external delivery
acceptance. Release, screenshot-accuracy, proactive-alert and native gates under
tasks 4–8 remain part of the unchanged roadmap.
