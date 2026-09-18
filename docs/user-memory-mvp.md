# Personal memory and evidence retrieval MVP

Implemented in the local WhatsApp agent; no schema migration, vector database, or embeddings.
Explicit commands and lookups remain model-free. Natural preference suggestions now use a
bounded model call; see [conversation learning and telemetry](conversation-learning-telemetry.md).

## Try in WhatsApp

- `I prefer aisle seats`
- `Actually, I prefer window seats`
- `Change my home airport to SFO`
- `Remember that I avoid tight connections`
- `Set my quiet hours to 22:00-07:00 America/Los_Angeles`
- `What do you remember about me?`
- `What is my seat preference?`
- `Forget my seat preference`
- `Forget that I avoid tight connections`
- `What time is my Seattle flight?`
- `Does my Seattle ticket include a checked bag?`
- `Search my documents for DL2635`

## Storage and retrieval

Explicit preferences reuse `preferences`, scoped by tenant and user, with confirmed status, timestamp, provider, internal message ID and external message ID. Changes replace the current preference. Home-airport changes also update the existing canonical User field. Freeform notes are limited to 500 characters and deduplicated by normalized text. Memory display returns up to 20 preferences.

Forgetting deletes the saved preference, not the original message, trip, or photo. Original chat text is not searched to reconstruct forgotten preferences. These commands are not an account-wide data-deletion API. Quiet hours are saved only; reminder delivery remains disabled.

Named trip queries resolve airport/city/flight clues locally, then filter owned trips in SQL. Only the chosen trip's items and travelers are loaded, not actions/approvals/executions or every trip's flights. A cached active-trip choice remains sender-conversation scoped. Listings and ambiguous choices still retrieve trip summaries. A photo-batch summary pins its pending-flight question to that batch's source message; older pending photos remain FIFO fallback only when no active review is pinned. Ordinary trip questions do not fetch pending photo content.

Booking-evidence search uses PostgreSQL full-text search over existing reservation-extraction excerpts. Results must belong to the sender, tenant, selected owned trip and matching source flight. At most three excerpts are returned with private source-photo references and receipt dates. No excerpts are passed to a language model; document text is treated as evidence, never executable instructions. Missing evidence produces an explicit uncertainty response.

## Deliberate limits

This is lexical retrieval, not semantic/vector RAG or per-user model training. It searches flight-linked booking extractions, not arbitrary unlinked documents or the entire chat history. Entitlements are not inferred from missing text or stale airline status shown in a screenshot. Conflicting documents remain visible as excerpts, not automatically resolved.

Full-text vectors are computed over existing scoped JSON at query time. An indexed fragment table requires a separately approved migration if profiling or retrieval quality warrants it. Large trip inventories, date-specific disambiguation, automatic preference writes, reminders, and invitation sharing are not added by this slice.

Verification: service/channel/API/graph/schema tests plus isolated PostgreSQL tests cover memory persistence, correction, forgetting, explicit provenance, same-tenant different-user isolation, cross-tenant isolation, button regressions, SQL trip selection, matching evidence and missing evidence. Existing Seattle data was also read through the runtime without creating personal preferences or sending test messages.
