# VAYCA dependency-based roadmap

2026-09-06 · Planning only. Product scope: WhatsApp-first active-trip companion, then an owned native view. [Audit](VAYCA_PRODUCT_AUDIT.md) · [Architecture](VAYCA_TARGET_ARCHITECTURE.md) · [Tasks](VAYCA_NEXT_ACTIONS.md).

## First recommended milestone: a trustworthy single-trip pilot

An opted-in traveler sends a batch of confirmations, receives one complete itinerary, asks a contextual question, changes one plan, and sees the same durable revision through chat and the private link. Restart the service, replay a webhook, and deliver a controlled flight change: nothing is lost, no other user's data appears, and exactly one relevant alert reaches the intended recipient with a recorded delivery result.

This milestone spans stabilization and the smallest monitoring slice. It is not “add more APIs.” Complete its gates before inviting unrelated real travelers. All targets below are proposed acceptance criteria, not measured current performance.

## Operator verification track — Agent Lab

The private Agent Lab is supporting operator infrastructure, not a traveler-facing
web phase. Its local launcher supervises the API and synthetic inbox worker only
after application and checkpoint migrations have been run explicitly. The native
app remains the verification surface for maps and itinerary visuals.

The workflow is deliberately evidence-first: run the deterministic mock
regression suite before live routing; retain persisted per-case history, hard
pass/fail status, failures, and cost status; and keep the separate evaluation
budget ledger's `used` and `reserved` amounts bounded. Evaluations accept
`execution_mode=mock|live`, `judge_mode=none|openai|ollama`, and
`purpose=regression`. Comparison uses explicit baseline/candidate evaluation IDs
and a calibration ID.

Calibration requires the active
`VAYCA_EVAL_CALIBRATION_DATASET_VERSION` (default `operator-reviewed-v1`), a
present dataset hash, and matching prompt/model/rubric/policy evidence. A new
dataset version requires a new calibration; prompt, model, or rubric changes do
as well. Reviewed calibration examples are uploaded as JSON, not inferred from
feedback.

Negative feedback can create a draft regression candidate with source
session/run references and no copied raw feedback text. Operators must review
the source in Playground and submit an expected JSON artifact before a regression
case is accepted. Release records are operator-attested evidence only: they do
not invoke Git or deployment and mark synthetic smoke as unverified. Cloud
evaluation stays disabled unless explicitly enabled with the existing server-side
key after local mock evidence passes.

## Phase 0 — Safe, durable foundation

- **Objective:** eliminate unsafe identity/publication boundaries and silent data loss.
- **User outcome:** their trip remains private and survives a restart; failures do not look like success.
- **Engineering:** fail-closed private ingress; verified WhatsApp linking; scoped checkpoint/object access; sanitized public projections; cache purge on identity changes; durable inbox/batches/outbox; private persistent media; production config validation; blocking Python CI and secret scanning; honest mobile privacy/actions.
- **Dependencies:** none; first agree to Python as canonical pilot backend. Existing public mobile endpoints need containment even if mobile work is paused.
- **Success:** all P0 security cases rejected in two-user/two-tenant tests; replay/crash matrix has zero lost jobs or duplicate business side effects; restore test passes; no fake provider presented as live.
- **Not building:** new recommendations, social features, booking integrations, K8s expansion, new channels.

## Phase 1 — A trip you only explain once

- **Objective:** complete import, identity of trips/segments, and contextual edits.
- **User outcome:** “What time is my Seattle flight?” resolves correctly; missing screenshots are acknowledged; one lunch edit updates the existing trip link.
- **Engineering:** field provenance and verification state; dated flight occurrence matching; connection-date inference with ambiguity checks; tenant-scoped context pack; one batch completion ledger; expected-revision edit/undo; small verified preference onboarding; human timezone labels; compact trip-first screen.
- **Dependencies:** Phase 0 authority/persistence and a redacted evaluation corpus.
- **Success:** ≥95% exact flight number/date/airport extraction on supported-format corpus; 100% attachment accounting; ≥95% contextual trip selection with no silent merge in ambiguity cases; ≥95% single-edit success; zero fixed-booking changes without permission. Report unsupported formats separately.
- **Not building:** broad inbox ingestion, arbitrary document understanding, itinerary optimization or embedding infrastructure.

## Phase 2 — A quiet, reliable travel-day companion

- **Objective:** close observation → material change → useful delivered alert.
- **User outcome:** knows the changed gate or connection risk, what it affects, and what to do next; stale data is clearly labeled.
- **Build order:** the executable local contract is [flight change detection build order](codex/flight-change-detection-build-order.md): synthetic provider → canonical comparison → durable state/history → worker replay safety → consent-scoped outbox → no-send delivery → controlled provider pilot → bounded replan.
- **Engineering:** due-job lease/retry, provider freshness contract, normalize gate/terminal/cancellation/estimates, transition-based dedupe, alert relevance/cooldown, opt-in/quiet hours, channel eligibility/template handling, notification receipts, on-call diagnostics; first check-in reminder configurable from verified carrier rules.
- **Dependencies:** Phase 1 flight occurrence identity, real provider entitlement and Phase 0 outbox. Account/template approval and delivery evidence are external release gates.
- **Success:** internal change-to-enqueue p95 <30 seconds; provider-observation-to-delivery p95 <2 minutes where provider/channel permit; 100% time-sensitive statements carry source/retrieval time; zero duplicate alerts on replay; ≥90% pilot alerts rated useful. Separately report provider polling lag and missing receipts.
- **Not building:** promise of airline-grade real-time guarantees, SMS fallback without consent, broad destination/security advisories, notifications to non-users.

## Phase 3 — Fix today without breaking bookings

- **Objective:** one bounded, constraint-aware replan.
- **User outcome:** “We're tired and 45 minutes late” produces a simpler afternoon while keeping a fixed dinner booking.
- **Engineering:** fixed/movable/unknown item semantics, verified locations/travel duration and opening hours, weather relevance, participants/preferences, revision-bound change proposals, conflict preview and undo.
- **Dependencies:** trusted Phase 1 state and Phase 2 freshness; licensed routing/place data where needed. Search results alone do not prove live availability.
- **Success:** 100% fixed reservation preservation in evaluation; no infeasible travel-time proposals on the supported corpus; ≥80% proposals accepted with ≤1 correction in a small pilot; no booking falsely claimed.
- **Not building:** global trip solver, autonomous purchase/cancellation, inferred medical/accessibility profile.

## Phase 4 — Native continuity and small-group coordination

- **Objective:** the same trip across WhatsApp, native and invited travelers.
- **User outcome:** glance at Next/Today offline; invited partner sees shared plans but not private booking codes or unrelated flights.
- **Engineering:** authenticated native canonical API adapter; explicit legacy ID migration; principal-scoped offline cache; trip invite/accept/revoke; owner/editor/viewer roles; participant-targeted changes; private/public snapshot distinction; optional post-trip “keep these places” review.
- **Dependencies:** single source of truth; authorization matrix; native device QA. WhatsApp is already the initial distribution channel, not a late-phase rewrite.
- **Success:** same revision on both clients after refresh; offline display has age label; revoke blocks future reads/sends; no unauthorized recipient; ≥50% pilot travelers reuse a saved preference/place on their next trip (validate target after baseline).
- **Not building:** group voting system, split expenses, social feeds/rankings, messaging arbitrary contacts, all-channel parity.

## Phase 5 — Earned external actions

- **Objective:** execute a narrow, valuable external action only after reliable read/propose workflows.
- **User outcome:** user explicitly approves the exact restaurant reservation details, then receives verified external confirmation or an honest failure.
- **Engineering:** approved partner integration; quote/availability expiry; recipient/amount/terms bound to approval; external idempotency; timeout reconciliation; cancellation/compensation behavior; audit and privacy review; limited email/calendar OAuth only if pilot demand justifies it.
- **Dependencies:** partner access, economics, policy/legal review, production operations and all previous safety gates. OpenTable access is an approval dependency, not a free open API assumption ([official documentation](https://docs.opentable.com/)).
- **Success:** zero unauthorized actions; every ambiguous timeout reconciled before retry; all successful claims backed by provider confirmation.
- **Not building:** travel marketplace, payment credential storage, broad autonomous purchasing, mass multi-agent coordination.

## Sequencing rule

Security containment → durable state/delivery → contextual accuracy → one proactive magic moment → constrained replanning → shared/native continuity → external actions. Move a phase only when its acceptance evidence exists. Reassess prioritization using observed traveler frequency × failure severity × differentiation × feasibility, not feature novelty.
