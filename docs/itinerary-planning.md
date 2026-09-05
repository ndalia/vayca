# Editable itinerary MVP

The WhatsApp agent now proposes dining, activity, hotel, transit and other plans. Each proposal
needs **Save plan** or **Discard**. Existing imported flights remain visible but cannot be edited
through the plan editor. Status is explicit: idea, planned, booked or cancelled. These labels do
not create/cancel reservations with a venue.

Try: `Dinner with Maya at Spinasse on September 11 at 7 pm for 90 minutes` (on a trip containing
that date), `show my itinerary`, `move dinner to 8 pm`, `what am I doing tomorrow`, or
`recommend a relaxed afternoon`. Ambiguous trips are selected using the existing WhatsApp
trip buttons. Missing date/time details prompt a question. Open-ended trip creation and camera-roll
reconstruction are not part of this slice; start with an existing reconstructed trip.

## Editor

The small mobile-friendly editor is served by the agent itself at `/itinerary`; this is not a
new `apps/web` product. It supports day filtering, adding plans, editing date/time/timezone,
location, duration, notes and status, and overlap warnings. Unscheduled items stay visibly separate.
Plans are stored in the existing `trip_items` table and audited; no migration is required.

Short-lived links are issued only for the owned, selected trip in the sender's conversation.
They expire after two hours. Issuing another link for the conversation revokes the previous one.
Anyone holding the link can edit that single trip, so do not forward it. The raw token lives in
the URL fragment until the app removes it and keeps it in tab session storage; the server stores
only its hash. APIs accept this bearer token, not client-supplied tenant/user IDs. Responses are
no-store, have no referrer, reject framing, and load no third-party scripts or media.

Updates require a matching revision; conflicting edits return 409. Browser creates carry an
idempotency UUID so retrying an uncertain save does not duplicate it. Imported-flight edits,
out-of-trip start dates, invalid timezones and ambiguous/nonexistent DST clock times are rejected.
“Cancelled” is a recoverable local status, not deletion or a cancellation sent to a provider.

`ITINERARY_BASE_URL` controls WhatsApp links and is intentionally unset until a phone-reachable
origin is approved. The existing Cloudflare proxy remains webhook-only. To enable later, allow
only the exact editor path, its two static assets and protected editor API routes, preserving the
block on all other private/admin APIs. Do not expose the whole agent port through a tunnel.

## Web recommendations

On-demand recommendations use the configured `RECOMMENDATION_MODEL` (default `gpt-4.1-mini`)
with the existing OpenAI key and [Responses web search](https://developers.openai.com/api/docs/guides/tools-web-search).
This incurs model usage plus web-search charges. There is at most one tool call per request and
five attempts per user per hour; failures count toward that limit. Output is bounded to three
options and 1,000 tokens. Only the request, destination, trip dates and busy windows are supplied,
not phone numbers, booking codes, raw photos or the full conversation.

An option must cite a URL present in the returned search metadata. Attribution `utm_` parameters
are ignored when comparing URLs; other query parameters are preserved. Unverified options are
discarded. Sources are displayed as clickable links. Choosing an option opens an editable **idea**;
it is not persisted until Save. Hours, availability, travel-time buffers and weather suitability
are not guaranteed by this MVP and should be checked before committing to a plan.

## Verification

- 58 service/channel/API/graph/schema tests and 7 isolated PostgreSQL tests passed.
- Real model smoke test extracted September 11, 19:00 America/Los_Angeles, 90 minutes.
- Real web-search smoke test returned two options with matching source URLs.
- At 390×844, edited a synthetic dinner from 19:00 to 20:00 through the actual API; reloaded and
  verified it remained 20:00. The temporary fixture used the isolated test database, not real trips.
- Cross-user ownership, wrong/rotated tokens, stale revisions, imported-flight protection,
  duplicate creates, out-of-trip dates and DST validation have regression coverage.
- Phone-side editor access through Cloudflare has not been enabled or verified.

Local live data remains in the existing `vayca` database. Test data is isolated in
`vayca_intake_test_0904`. No production deployment, booking action, invitation, reminder send,
or camera-roll import was performed.
