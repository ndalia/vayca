# Product cohesion: VAYCA itinerary changes

Status: the primary traveler slice is implemented and verified locally. The product name in the
repository is VAYCA. The canonical traveler service is `services/vayca-agent`; `apps/mobile` is the
native photo/discovery surface and there is intentionally no `apps/web` product.

## Outcome

VAYCA now supports one coherent change loop:

1. A traveler opens an existing itinerary or starts from the existing WhatsApp planning flow.
2. They press **Change this plan** to open a native modal, or send the same request to VAYCA in
   WhatsApp.
3. VAYCA interprets the request in the current trip/day scope and returns a small, sourced set of
   alternatives. The saved itinerary is unchanged while the proposal is pending.
4. The traveler selects an option. The service rechecks authorization, revision, protected items,
   schedule, provenance and status before atomically saving VAYCA-managed `TripItem` rows.
5. The editor, a later conversation message, and refresh all read the saved agenda. An internal
   undo restores the prior VAYCA-managed rows without claiming to reverse a reservation.

The modal keeps the itinerary focused on the plan. **Text Vayca instead** opens WhatsApp with only
the typed request prefilled; if WhatsApp asks for a contact, the traveler chooses the existing VAYCA
chat. No new messaging provider or booking action was added.

## Problems found and repaired

These were observed in the repository or during the implementation check, rather than inferred
from an old wishlist:

1. Initial recommendation drafts were conversation metadata, while the authoritative itinerary is
   `TripItem` state. The existing draft/approval path in
   `services/vayca-agent/src/vayca_agent/services/itinerary_drafts.py` did not provide a shared,
   revision-checked replan mutation.
2. Recommendation/Places presentation and the editor had separate interaction paths. A selected
   suggestion could be useful in the review surface without becoming the same durable state later
   read by the editor. The relevant boundaries were
   `services/vayca-agent/src/vayca_agent/api/places.py`,
   `services/vayca-agent/src/vayca_agent/services/plan_conversation.py`, and
   `services/vayca-agent/src/vayca_agent/api/itinerary.py`.
3. Actionable change language could fall through generic conversation intent/model handling. That
   made “I’m tired; make this easier, but keep dinner” less deterministic than a plan change should
   be. `plan_intent`, the existing-trip route, and runtime fallback now recognize the bounded replan
   intent before recommendation fallback.
4. The editor had no targeted change entry point or structured proposal state. It now exposes one
   contextual button and renders `replan_proposal`/`last_replan_change` from the protected editor
   API. During browser QA, a first inline-panel version also exposed a CSS `hidden`/`display` clash;
   moving the content into a native `<dialog>` removed that failure mode.
5. Before this slice, the acceptance path had no shared replan snapshot/undo semantics. The new
   operation preserves imported/booked/past/unrelated rows, cancels only affected VAYCA-managed
   rows, records before/after revisions and audit data, and restores only a still-valid snapshot.

## Reuse and consolidation

- `services/vayca-agent/src/vayca_agent/services/itinerary_replanning.py` is the single replan
  application operation. It reuses `get_or_freeze_draft`, `build_day_draft`, `PlanInput`,
  `save_plan`, `agenda`, `undo_plans`, existing authorization, audit and offline mutation patterns.
- Conversation metadata holds only the pending proposal and last undo reference; accepted itinerary
  state remains in the existing `trip_items` table.
- WhatsApp and the editor call the same structured replan/accept operation. Channel-specific work is
  limited to message/button rendering already supported by the WhatsApp adapter.
- No database migration, provider, cloud service, graph store, orchestration framework, or parallel
  planner was added. Existing recommendation and Places code remains available for its current
  journeys.

## Authoritative request-to-plan path

```text
modal input or WhatsApp text
  -> plan_intent / is_replan_request
  -> create_replan_proposal
  -> authorized agenda + frozen sourced candidates + deterministic day draft
  -> proposal stored with input revision, scope, expiry and audit event
  -> option selection in modal or WhatsApp
  -> apply_replan: auth + revision + protected-item + schedule validation
  -> save_plan / TripItem transaction + replan audit snapshot
  -> agenda on refresh or plan_reply on the next message
  -> undo_plans for a validated internal restoration
```

Key files:

- Core: `services/vayca-agent/src/vayca_agent/services/itinerary_replanning.py`
- Text routing: `services/vayca-agent/src/vayca_agent/services/plan_conversation.py`,
  `conversation_state.py`, `runtime.py`
- Protected API: `services/vayca-agent/src/vayca_agent/api/itinerary.py`
- Persistence/undo: `services/vayca-agent/src/vayca_agent/services/plans.py`
- Traveler surface: `services/vayca-agent/src/vayca_agent/static/itinerary/index.html`,
  `editor.js`, `style.css`

## Milestones

| Milestone              | Result                                                                                                                                      |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Baseline and diagnosis | Complete: traced the existing draft, conversation, API and editor paths; added regression coverage around the primary scenario.             |
| Shared state and logic | Complete: one typed, scoped, revision-bound operation over existing plan records.                                                           |
| Complete loop          | Complete: grounded proposal, protected commitments, atomic accept, refresh/follow-up consistency and internal undo.                         |
| Product polish         | Complete for this slice: compact targeted diff, uncertainty/source display, duplicate-submit guard, native modal and WhatsApp text handoff. |
| Verify and simplify    | Complete locally; live-provider delivery and native mobile viewport checks remain deferred.                                                 |

## Acceptance coverage

Covered by the new unit/integration tests and the real local browser check:

- Optional afternoon change with a protected 7:30 p.m. dinner.
- Less-walking/tired request produces bounded alternatives and preserves dinner.
- Candidate source URLs and unknown hours/travel are shown as uncertainty; new items remain
  `planned`, never `booked`.
- Option two selects the intended pending proposal; repeated acceptance is idempotent.
- Saved rows and revision survive API/editor refresh; a follow-up agenda message uses the accepted
  state.
- Undo restores the previous VAYCA-managed itinerary while retaining the protected dinner and audit
  history.
- Request-scoped pacing/budget language does not write a permanent profile preference.
- Existing repository regression coverage continues to pass.

The following brief cases were not newly exercised in this slice and are not claimed as live proof:
later-arrival conflicts across days, numeric spending reconciliation, dietary/time-window ranking,
closed or overnight-hours fixtures, friend-attributed preferences, rejected proposals with new
facts, out-of-order proposals/fact changes, no-feasible-option clarification, provider failure,
cross-user isolation against a live deployment, hostile provider content, and real WhatsApp delivery.
They remain appropriate follow-up acceptance fixtures rather than reasons to broaden this change.

## Verification

The required repository gate passed against a dedicated disposable loopback PostgreSQL 17/PostGIS
database after the older local PostgreSQL 14 instance was found to lack the installed PostGIS
control file:

```sh
TEST_DATABASE_URL='<dedicated disposable Postgres/PostGIS URL>' \
UV_CACHE_DIR='/private/tmp/vayca-uv-cache' \
sh tools/check-ci.sh all
```

Result: exit 0; Python `761 passed, 2 warnings`; editor Node tests `15 passed`; Prettier clean;
workspace lint `14 successful`; typecheck `14 successful`; workspace tests `5 successful`; build
`3 successful`. The two warnings are the existing Starlette
`HTTP_422_UNPROCESSABLE_ENTITY` deprecation in `main.py`, not this change.

Additional targeted checks:

```sh
# Run these from services/vayca-agent.
node --check src/vayca_agent/static/itinerary/editor.js
node --test tests/editor_navigation.test.cjs
PYTHONPATH=src .venv-ci/bin/python -m pytest -q \
  tests/integration/test_sightseeing_conversation.py
```

The focused integration result was `10 passed`; the primary replan test was also run independently
with `1 passed, 9 deselected`. The pure replan suite passed as part of the full Python gate.

Browser observation, using the real local API and a synthetic non-production Paris itinerary:

1. The itinerary opened with only the **Change this plan** button; no replan form occupied the
   timeline.
2. Clicking it opened a native modal with the request field, **Text Vayca instead**, **Find
   alternatives**, three comparable options, source links, preserved dinner text and uncertainty
   text.
3. The typed request updated the WhatsApp URL to the encoded request. Selecting option two closed
   the modal and displayed “Updated 2030-01-02. Reservations were not changed.”
4. Refresh showed the saved cancelled optional item and unchanged dinner. Opening the button again
   exposed **Undo last replan**; undo closed the modal and restored the prior optional item.
5. The inspected browser viewport was desktop-sized. A separate live mobile viewport and actual
   provider/WhatsApp send were not run.

## Safe development procedure

Use a disposable local Postgres/PostGIS database, run the repository migrations and checkpoint setup,
then start the API on loopback with `APP_ENV=development` and `CHECKPOINT_AUTO_SETUP=false`. Seed
only synthetic trip/user/tenant rows and HTTPS example source URLs. Open the private itinerary grant
in a local browser, exercise the modal/text path, and inspect the database revision, TripItems and
audit rows afterward. Do not use production credentials, real traveler media, provider calls, real
WhatsApp delivery, reservations or cancellation endpoints. No migration or additional deployment
configuration is required for this slice.

## Remaining limitations

Replanning currently ranks the existing frozen sourced option set and uses existing conservative
travel/hour evidence; it does not refresh live prices, hours or routing in this flow. Unknown values
stay unknown and are surfaced. The WhatsApp link is a generic click-to-chat handoff because the
repository does not expose a public business phone number to the browser. The native Expo surface
is not yet bridged to this Python itinerary operation, and a native mobile viewport was not live-
verified. These are explicit boundaries, not simulated completion.
