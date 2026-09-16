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
Plans are stored in the existing `trip_items` table and audited. Preserved links require the
sharing migration noted below.
On a dated day, **Reorder** supports a drag handle and Move earlier/later controls for flexible
VAYCA-managed stops. Imported flights and booked plans stay fixed. Saving the order is immediate;
**Recalculate timing** is an explicit follow-up that compacts flexible stops from their saved
durations and approximate coordinate-based travel estimates, without changing reservations.

The compact view shows one tappable summary per flight or plan, grouped by readable local dates.
Native `details` disclosures reveal arrival dates, timezones, duration, provenance and editing.
Meals/activities use a sand-tinted treatment; flights use paper/cobalt. Research is collapsed until
requested. Expanded rows survive refresh. No images, external fonts or UI dependencies are loaded.
Visual and interaction checks used a synthetic five-item itinerary at a measured 390px CSS width,
including flight expansion, meal editing, research disclosure and no horizontal overflow.

New owner links are preserved, revocable browser sessions with no automatic expiration. Asking
for another itinerary link does not invalidate a saved one. **Share & preserve** exposes a private
link to copy, upgrades a still-valid legacy two-hour link, and lets the owner reset private links
for this trip. Resetting invalidates previous owner sessions and legacy grants; it does not revoke
separate shares. Old links that already expired still need a fresh link from VAYCA.

Sharing offers **Anyone with the link** (view only), **One person**, and **Whole group** (up to 100
recipients). Person/group invitations offer view or edit access. A person invitation goes to the
first VAYCA recipient who claims it; forward it only to the intended person. Each recipient copies
the invitation's `accept trip …` command into their own VAYCA conversation, where their verified
identity claims access and receives a private, preserved browser link. The group uses one invitation
for multiple identified recipients. Sharing does not create friendships or send messages by itself.

**Keep until I revoke** is the default. Optional 30-day and 90-day lifetimes limit the invitation or
public link; claimed recipient access persists until revoked. Owners can inspect and revoke shares
in the same dialog, which also revokes access and sessions granted by that invitation. To change
a recipient from view to edit (or back), revoke their old share before issuing the new invitation. A public
view link never grants edits or reads private draft recommendations. Edit sessions check their
issued mode as well as current recipient permissions, so an old view session cannot gain edits.

Friends can ask “show me trips shared with me” in their own conversation. Access reads the owner's
live canonical itinerary, rather than a copied snapshot. Tokens live in URL fragments until the
editor removes them and keeps them in tab session storage; the server stores only hashes. Trip IDs
alone grant no access. Responses are no-store, have no referrer and reject framing. Google Maps
iframes are the only third-party content allowed; their referrers contain only the website origin.
Apply migration `0028_preserved_itinerary_links` before deploying this capability.

Links include a non-secret `?trip=<id>` to give each trip a distinct browser URL. The fragment
remains the credential; the trip ID alone grants no access. Tab storage is keyed by trip, and
the editor refuses to render a different trip than the URL names. New fragments and restored
browser snapshots trigger a reload so reusing a WhatsApp browser tab cannot retain old trip data.
Run `node --test services/vayca-agent/tests/editor_navigation.test.cjs` for navigation regressions.
Saving a plan does not rotate the editor grant or claimed access: the same valid link reads the
updated trip.
The editor refreshes when it regains focus or becomes visible after WhatsApp, unless an edit
dialog is open. Refresh remains available manually; an expired or revoked link still needs renewal.

Updates require a matching revision; conflicting edits return 409. Browser creates and edits carry
an idempotency UUID so retrying an uncertain save does not duplicate it. Imported-flight edits,
out-of-trip start dates, invalid timezones and ambiguous/nonexistent DST clock times are rejected.
“Cancelled” is a recoverable local status, not deletion or a cancellation sent to a provider.

The editor service worker caches its shell, while IndexedDB keeps the latest sanitized itinerary
snapshot and ordered VAYCA-managed plan mutations. Offline views show the last-synced time. A
reconnect or focus replays queued changes with their base revision and access identity; a 409 keeps
the local mutation and offers **Keep my change** or **Use server version**. Imported bookings and
flights remain read-only offline.

`ITINERARY_BASE_URL` controls WhatsApp links. On September 5, the user approved extending the
temporary Cloudflare tunnel to the editor. The local agent now runs with this variable set to the
existing tunnel origin. It is a process environment setting, not a permanent deployment.
`services/vayca-agent/scripts/phone_test_proxy.py` binds to localhost:8081 and permits only the
WhatsApp webhook, exact editor/assets paths and the protected editor API methods. The agent itself
binds to localhost:8000. All other private/admin paths remain blocked.

Start the proxy with `services/vayca-agent/.venv/bin/python services/vayca-agent/scripts/phone_test_proxy.py`;
run the same command with `--check` to test its route allowlist. Keep Cloudflare pointed at
`http://127.0.0.1:8081`, never the whole agent port. Set `ITINERARY_BASE_URL` to the current HTTPS
tunnel origin when starting the agent. If a new tunnel gets a different hostname, update this
setting and Meta's callback before testing. The laptop, agent, proxy and tunnel must stay running.

## Web recommendations

On-demand recommendations use the configured `RECOMMENDATION_MODEL` (default `gpt-4.1-mini`)
with the existing OpenAI key and [Responses web search](https://developers.openai.com/api/docs/guides/tools-web-search).
This incurs model usage plus web-search charges. There is at most one tool call per request and
five attempts per user per hour; failures count toward that limit. Output is bounded to three
focused options or up to eight options for a broad sightseeing request (1,500/2,600 output-token
ceilings respectively). Only the request, destination, trip dates and busy windows are supplied,
not phone numbers, booking codes, raw photos or the full conversation.

An option must cite a URL present in the returned search metadata. Attribution `utm_` parameters
are ignored when comparing URLs; other query parameters are preserved. Unverified options are
discarded. Sources are displayed as clickable links. Choosing an option opens an editable **idea**;
it is not persisted until Save. Hours, availability, travel-time buffers and weather suitability
are not guaranteed by this MVP and should be checked before committing to a plan.

Set `RECOMMENDATION_PROVIDER=google_grounding` with `GOOGLE_MAPS_GROUNDING_API_KEY` and
`GOOGLE_PLACES_API_KEY` for low-cost discovery and at most two essential Place Details checks.
Unverified suggestions use the Discovery tier, retain source links and do not claim checked hours
or dietary facts. See [recommendation cost controls](recommendation-costs.md) for budgets and limits.

Set `RECOMMENDATION_PROVIDER=google_places` with `GOOGLE_PLACES_API_KEY` to use the provider-neutral
Places API (New) adapter and the same deterministic ranking pipeline. Results link to Google Maps;
they are suggestions, not reservations. Leave the provider as `web` to keep the existing OpenAI
web-search path.

## Multi-day sightseeing drafts

Broad sightseeing requests ask trip-specific questions in WhatsApp before searching, even when a
profile already exists: famous/local balance, activity pace, interests, food, transport and
must-sees. Short tap choices and typed answers are supported. A summary then offers **Build my
draft**, **Change answers**, or **Pause**. No itinerary search runs before this confirmation.
The private editor only reviews suggestions and saved details; its old discovery endpoint
returns a message directing older clients back to WhatsApp. Choices are stored with the owning conversation and
trip, and stale buttons cannot answer a newer question.

Google Places searches category/style combinations in batches of two, stopping when enough
eligible varied candidates are available. The default provider budget is 12 calls, including
the city lookup. See [recommendation cost controls](recommendation-costs.md) for field selection,
limits and the Grounding Lite discovery path. Source and quality gates still apply. A ten-day trip targets
30 stops at three per day or 50 at five per day. Existing dated commitments consume capacity;
existing titles and duplicate places are excluded. Missing coordinates and unsuitable results
leave visible open slots rather than fabricated places. Trips are bounded to 30 days per draft.

The famous/local split is a retrieval preference, not a verified measure of how famous a venue
is. Days use straight-line geographic proximity (an 8 km group radius) and do not claim walking
times, opening hours, ticket availability, or exact schedules. Drafts persist in the owned
conversation and remain available through refreshed private links. Each day expands into its
sources and editable ideas; saving an idea preserves the suggested day in its notes. Existing
bookings are never overwritten. Full route-time and opening-hour scheduling remain future work.

## Reviewing suggested days

The private editor now shows each suggested stop as a timed card, using the same sand treatment
as saved plans. **OK, add to plan** saves the displayed local date/time and visit duration as a
planned item. **Change details** opens those fields for editing before saving. Unscheduled
recommendations remain ideas. Existing saved plans stay authoritative.

Each day includes a Google map when the Embed key is configured. Walking times in the itinerary
remain the existing buffered estimates. Detailed timing assumptions and source explanations
are expandable.

**Substitute** offers up to six unused sourced candidates. The protected editor API rechecks the
current owned draft, rejects stale or unfit choices, and persists the replacement only if it fits
the same day. The draft is recalculated, so other suggested times can shift; saved plans are
preserved. **Reject this stop** removes the candidate from the persisted draft and recalculates
from the remaining sourced options. No provider call is needed for either action. For a different
direction, return to WhatsApp and send **Plan my trip**. New searches use the existing provider budget.

Verification for this change uses the full workspace/agent gate with the dedicated local
`vayca_test` database, including persistence, stale-choice, closed-venue and revoked-link cases.
Phone-width browser QA uses synthetic data in the private editor; actual WhatsApp phone use and
Expo-native rendering are not part of this editor verification.

## Destination, food and transport preferences

Planning asks for the famous/local mix, activity pace, interests, food preferences, transport,
and must-see places before displaying a draft. Paris offers six familiar sights as a numbered
list in WhatsApp; other destinations accept named must-sees. Custom
food requests can include cuisines and dietary needs. Transit choices include walking, public
transit, metro/subway, bus, and taxi/rideshare; Paris explicitly names its Métro/bus options.
The Paris starting list and transport labels are grounded in the
[official tourist office](https://parisjetaime.com/eng/).

Google retrieval first resolves the destination's locality boundary, restricts searches to it,
and checks returned coordinates against it. Unknown boundaries fail closed. Reopened legacy
drafts require destination evidence in their stored addresses, so an unrelated London cluster
cannot become a Paris day simply because its own places are near each other. Saved plans remain
unchanged. The boundary lookup counts within the existing provider budget.

Must-sees receive explicit searches and scheduling priority; unverified or unfit requests are
listed. A nearby lunch can be inserted into the reserved midday window, with travel buffers on
both sides. Verified dietary fields are required when a supported dietary restriction is named;
unknown menus leave lunch open. Allergies still require confirmation with the venue. Cuisine
preferences shape retrieval; they are not an allergen-safety guarantee.

Cards display a short provider description (or its place category) above the source explanation.
Planning requests Google's editorial summary and dietary fields, which use its applicable
Places field pricing. No live provider calls were made for these development checks.
Transport changes estimated leg durations. Short public-transit hops remain walking legs;
longer legs use the chosen mode. These are geographic estimates with buffers, not live transit
routes, traffic times, or ticket availability. Provider field and restriction behavior follows
[Google's Text Search reference](https://developers.google.com/maps/documentation/places/web-service/reference/rest/v1/places/searchText).

## Verification

- 58 service/channel/API/graph/schema tests and 7 isolated PostgreSQL tests passed.
- Real model smoke test extracted September 11, 19:00 America/Los_Angeles, 90 minutes.
- Real web-search smoke test returned two options with matching source URLs.
- At 390×844, edited a synthetic dinner from 19:00 to 20:00 through the actual API; reloaded and
  verified it remained 20:00. The temporary fixture used the isolated test database, not real trips.
- Cross-user ownership, wrong/rotated tokens, stale revisions, imported-flight protection,
  duplicate creates, out-of-trip dates and DST validation have regression coverage.
- Public Cloudflare checks passed: editor/assets return 200, authenticated itinerary read returns
  200, unauthenticated reads/writes return 401, and private/admin routes return 404. Privacy headers
  survive the proxy. The unchanged webhook rejects an invalid verification token with 403.
- Replaying the real Meta verification secret was blocked by the safety review and not attempted.
  Actual phone interaction remains user-unverified; text `open itinerary` in WhatsApp to test it.

Local live data remains in the existing `vayca` database. Test data is isolated in
`vayca_intake_test_0904`. No production deployment, booking action, invitation, reminder send,
or camera-roll import was performed.

## Sand and olive review design

The user-approved review palette uses warm sand `#F4EBDD`, ink navy `#233044`, olive
`#59633A`, sand dividers `#D7C3AA`, and secondary text `#66594F`. This explicitly replaces
the earlier cobalt rule for the private itinerary editor. The native app and marketing site
are unchanged. System fonts and Georgia supply the editorial type without external font requests.

Review uses underlined day navigation, flat timeline rows, Google map embeds, and
**Keep** / **Change** controls. Change reveals editing, rejection and sourced substitutions.
Preferences stay in WhatsApp.
**Approve this day** saves the displayed stops through the existing owned, idempotent item API.
Requests run sequentially, stop on failure and reuse the same request IDs when retried; saved
stops are preserved. Controls are disabled during this action to avoid overlapping approvals.

Verification includes a regression for interrupted day approval, the full workspace/agent gate,
and synthetic browser checks of the phone layout, day filtering, changes and approval.

## Calendar days and Google map embeds

Each day has a small DAY 01 label, a weekday heading and its month/date underneath. Day numbers
count from the trip start, including days without events. Saved and proposed events share
one chronological timeline per day; filled dots mark saved events and outlined dots mark
proposals. Estimated transfers appear before the destination stop. All-days view orders the
same dated sections from the start of the trip to the end.

Set `GOOGLE_MAPS_EMBED_API_KEY` to the same value as `GOOGLE_PLACES_API_KEY`. Cloud Run maps
both variables from `vayca-google-places-api-key`; the key must allow the Places API and
**Maps Embed API** (`maps-embed-backend.googleapis.com`) for the itinerary website origins.
The authenticated agenda exposes only the map value. The page permits frames only from
`https://www.google.com`, and each iframe sends only the origin as its referrer. Place IDs or
destination-scoped addresses enter map URLs; private trip IDs,
notes, companions and editor tokens do not. Saved locations work after approval too.

Map iframes load lazily, use the existing day's travel preference, and show ordered directions
for walking/driving. Single stops use a place map. Each day lists every resolvable stop below the
frame so no location disappears when multi-stop transit days or routes over the Embed waypoint
limit use an explicitly labelled area map. Google Place IDs are used only when they are explicit
Google IDs; coordinates and then destination-scoped addresses keep provider/canonical IDs
from producing an unresolvable map. Individual saved stops retain Google Maps direction links.
Missing configuration shows a usable Google Maps link instead of a broken frame. Google map
tiles stay provider-rendered; the frame, caption and stop metadata use the paper/navy/olive
review palette. Google map routing does not overwrite the itinerary's estimated timings.

Google documents the Embed API as unlimited at no charge:
https://developers.google.com/maps/documentation/embed/usage-and-billing.
Embed parameters and minimum sizes:
https://developers.google.com/maps/documentation/embed/embedding-map.

## One itinerary across several cities

The questionnaire asks whether to keep days local, include nearby day trips, or combine cities.
Explicit ordered routes such as Paris–London (typed as `Paris-London`, `Paris and London`, or
`Paris → London`) stay within one trip and one draft. Vietnam–Thailand prompts city-level route
choices before retrieval; route starters are suggestions to select, not availability claims.
Users can type their own ordered list of two to six cities.

The confirmation shows dates split evenly across the ordered cities. Each city gets a share of
the existing provider-call and result budgets, separate geographic checks, and its local timezone.
Each day displays its city. Meals and activities stay within that leg; saved plans remain
authoritative. A conflicting saved plan in another city leaves that day open for adjustment.
Unknown city timezones leave suggestions unscheduled. Each city needs at least one trip day.

Intercity transfers are explicitly open and unverified. This slice does not book transport or
invent transfer durations; review the route dates and add travel plans before approving timing.
The normal change, substitute, reject and day-approval flow remains available for the combined
draft. Live provider quality and actual transport availability are not established by mock tests.
