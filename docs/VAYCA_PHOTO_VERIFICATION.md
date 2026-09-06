# Durable photo batches — 2026-09-06

## Implemented

Verified channel webhooks now use the existing owner-ordered inbox for photos,
not process-local timers. A receipt, job and batch membership commit together.
The batch key includes tenant, resolved owner, provider, channel and thread.
Concurrent arrivals are serialized with a short transaction-scoped advisory
lock; repeated delivery IDs neither add a photo nor extend the quiet window.
The Postgres skill guided indexed due/owner lookups and keeping provider I/O
outside database locks. No additional queue service or dependency was added.

Each photo job retains private capture metadata, its extracted document,
enriched segment inputs and canonical application results in its existing
`InboundWork.result`. A fresh worker resumes those checkpoints. Local media
writes use a private temporary file, fsync and atomic replacement; a complete
write can be recovered by its server-owned key even if its DB checkpoint was
not saved. Failed replacement leaves earlier bytes intact. This proves process
restart recovery, not disk-loss or disaster recovery.

The shared extraction writer locks the owned message and records a per-index,
per-segment receipt in the same transaction as the flight mutation. Reapplying
the same completed segment does not duplicate evidence, items or refresh
audits. Unlinked segments can be reconciled once neighboring flights are
available. Trip IDs now include attachment index as well as segment index.
The shared clock parser accepts valid 24-hour clocks while rejecting invalid
12/24-hour values.

After all member jobs are terminal and the five-second quiet window expires,
the worker creates one synthetic summary inbox job. It reconciles saved
unlinked segments, renders every affected trip, retains unresolved questions,
and includes received/unreadable/unlinked counts. One failed image does not
prevent later images in the same message from being extracted. The main card
body is capped with an explicit full-itinerary prompt; counts and questions
are appended separately. The first home-airport prompt is replayable.

The summary text is checkpointed. Its outbox intent, inbox reply stage and
batch completion commit atomically. A crash after enqueue/send does not
rerender or resend. New photos after closure start a new batch. Photo jobs
inherit the existing 90-second attempt timeout, 120-second lease and three-claim
ceiling. Permanent photo failures appear in the single batch summary; permanent
summary failure produces one actionable outbox notice. Unknown provider
acceptance retains the outbox's conservative no-resend policy.

## Verification

Passed: **136 Python tests**, focused Ruff/format checks, changed-document
Prettier checks, worker `--help`, and `git diff --check`. The existing Starlette
HTTP 422 deprecation warning remains. No native UI was changed in this slice.

Run from `services/vayca-agent`, against the disposable database only:

```sh
APP_ENV=test TEST_DATABASE_URL=postgresql+asyncpg://neha@127.0.0.1:5432/vayca_intake_test_0904 .venv/bin/pytest -q --tb=short
PYTHONPATH=src .venv/bin/python -m scripts.run_inbox_worker --help
```

The focused regressions cover:

- HMAC-signed WhatsApp image receipt/replay: no download, extraction or send in
  the HTTP request; a fresh worker completes the batch once.
- Actual cancellation after private-file write, capture checkpoint, document
  checkpoint and canonical write; no repeated download/OCR or duplicate item.
- Stale-claim fencing, wrong-tenant rejection, concurrent same-owner membership
  and separate batches for different owners using the same thread string.
- An undated ATL→STL connection preceding its SEA→ATL evidence, plus a failed
  image before a valid image in one message; both flight legs are reconstructed
  and one reply reports all three photos and the single failure.
- Actual cancellation before and after summary send, followed by fresh-worker
  completion without rerender; one outbox row and one send; a later photo starts
  a distinct batch. Repeated summary failure produces one actionable intent.
- Distinct new-trip IDs for separate attachments, home-prompt replay, invalid
  clock rejection, private file permissions and failed-write preservation.
- Migration `0007` upgrade/downgrade/upgrade on an empty disposable table;
  downgrade refuses to discard retained batch records.

## Rollout and remaining gates

No live migration, API restart, worker startup, cloud change, paid API call or
real recipient send was performed. Migration `0007_photo_batches` is additive
and required alongside `0003`–`0006` before the matching API/worker rollout.
Obtain approval and verify a backup/restore before touching live trip data.

Task 3 is not complete: full trip/plan command idempotency, media backup/restore and uncertain
provider acceptance reconciliation remain open. The subsequent
[source-identity slice](VAYCA_COMMAND_VERIFICATION.md) also deduplicates different
delivery IDs for the same owned source message and requires migration `0008`.
The subsequent [private intake slice](VAYCA_PRIVATE_INTAKE_VERIFICATION.md)
also uses durable photo batches for authenticated owned-attachment references.
Batch membership uses JSON for short quiet-window
batches; bulk imports should use normalized membership. The supported screenshot
accuracy corpus, deployed proof and native-device checks remain separate gates.
Tasks 4–8 and the full roadmap goal remain active.
