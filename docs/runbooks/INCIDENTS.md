# Incident runbook

Start with the request ID or reconstruction `correlationId`, then inspect API/worker structured logs. Do not print signed URLs, photo bytes, auth cookies, magic-link tokens, model inputs, or provider secrets.

- Reconstruction stuck: inspect job stage/attempt, retry the idempotent job without re-uploading, then move repeated failures to terminal state.
- Public/private exposure concern: unpublish the trip, revoke published derivatives, preserve the audit/event record, and inspect tenant/owner predicates.
- Upload abuse: disable the affected account/tenant path, preserve the import manifest, and check count/byte/rate limits.
- Auth incident: revoke sessions, rotate the auth secret through Secret Manager, and verify private trip reads with two tenants.
