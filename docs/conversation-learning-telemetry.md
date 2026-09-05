# Conversation learning and telemetry

## Test on WhatsApp

1. Send a genuine preference, for example `I usually avoid tight connections because I like a relaxed transfer`.
2. Vayca proposes a connection preference with **Save** and **Don't save** buttons.
3. Before Save, `What do you remember about me?` must not list the proposal.
4. After Save, ask `What is my connection preference?`.
5. `Forget my connection preference` removes it. Original messages remain stored.
6. Reply `helpful` or `not helpful` to record feedback on the most recent instrumented reply.

Learning currently covers seat, connection, and flight-time preferences. A short English
first-person preference cue triggers at most one call, using the configured `VAYCA_FAST_MODEL`
and existing OpenAI credential. Only the current message (8–600 characters) is sent; no trip
database, history, phone number, photos, or documents are included in that learning prompt.
Output is capped at 250 tokens, with a 15-second timeout and no SDK retries. Explicit memory
commands, weather/status queries, confirmations, and memory lookups add no learning call.

A literal supporting quote is required (trailing punctuation added by the model is trimmed).
The user must confirm before a preference is saved. One pending proposal per conversation
expires after 24 hours. New proposals, explicit corrections and forgetting invalidate old
buttons. Tenant and conversation ownership are checked; confirmation is transactionally locked.
Confirmed memories retain source message evidence separately from the confirmation message.

This is editable personal memory, not model-weight training. Feedback is recorded for operator
review; it does not automatically modify shared prompts, code, or other users' behavior.

## Inspect local telemetry

Run from the repository root (use the tenant/user IDs you want to inspect):

```sh
APP_ENV=development \
DATABASE_URL='postgresql+psycopg://vayca:vayca@127.0.0.1:5432/vayca' \
PYTHONPATH=services/vayca-agent/src \
services/vayca-agent/.venv/bin/python -m vayca_agent.telemetry \
  --tenant-id 00000000-0000-0000-0000-000000000001 \
  --user-id 00000000-0000-0000-0000-000000000002
```

This read-only report uses your existing local DB access and displays the latest 100 events.
No additional telemetry account, API key or public dashboard is needed. Rerun to refresh.
Events persist across agent restarts in the existing audit table.

Instrumented events include query route/timing/failure, selected trip ID, retrieved source IDs,
memory proposal usage, confirmed/rejected preferences, feedback, and direct-reply delivery.
Only allowlisted operational fields are stored/reported: no raw chat, preference quote/value,
document content, media URLs, recipient phone, credential, or exception body. Private memory
evidence still exists in the ordinary memory store, separate from telemetry.

Actual input/output/total tokens appear only when returned by the model. They are not whole-agent
usage totals: OCR/extraction and older graph runs are outside this instrumentation. The final
synthetic smoke test returned a valid preference using 288 input + 36 output = 324 tokens.
Dollar cost is not estimated; consult the billed provider/project for actual charges.

`GET /v1/telemetry?limit=50` also exists for an operator client, requires `INTERNAL_API_KEY`
even in development, and takes trusted `X-Tenant-ID` / `X-User-ID` headers. The local CLI does
not need that key. Keep this operator API off the public webhook tunnel; these are operator
credentials, not an end-user authentication API. The current webhook-only proxy exposes only
`/webhooks/whatsapp`.

`provider_accepted` means the messaging provider accepted the request, **not** delivered/read.
`console_accepted`, `duplicate`, `not_sent`, `provider_rejected`, and `failed` are distinct.
Telemetry failures cannot block successful replies. Durable outbound retries, provider delivery
receipts, full graph/model tracing, aggregate billing dashboards, and retention jobs are not
included. Historical messages are not replayed or backfilled automatically.
