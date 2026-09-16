Local rollout checkpoint (2026-09-07): migrations 0003–0009 and the updated WhatsApp
message path are now running on the local Mac. See [local rollout verification](VAYCA_LOCAL_ROLLOUT.md)
for evidence and remaining monitor/live-message gates. Earlier migration status below
is historical and remains applicable to cloud deployment, not this local database.

## 1. Contain exposed authority and publication

- **Status (2026-09-06):** code implemented and API regressions pass; native QA and deployed-origin verification remain blocked/unverified. Public sharing is text-only until trusted media derivatives exist. See [implementation verification](VAYCA_IMPLEMENTATION_VERIFICATION.md).
- **Priority:** P0
- **Goal:** no caller-selected identity or unintended public data access.
- **Why:** security findings S1, S5, S6 and S7 block real-user trust.
- **Affected systems:** Python private API/config/deployment; Fastify public profiles/trips; publication projection.
- **Implementation approach:** fail closed outside development; restrict private origin; project explicit public DTOs, omit unlisted from collections and raw evidence from publication. Disable publication until its negative tests pass. Preserve working webhook/editor authorization.
- **Dependencies:** none; inspect actual deployment before changing external settings and obtain deployment approval.
- **Acceptance criteria:** production missing authentication fails; forged UUID headers cannot read/write; all public routes exclude private email/IDs/evidence and unlisted trips; approved selected derivatives remain accessible.

## 2. Bind identities, checkpoints and attachments to their owner

- **Status (2026-09-06):** isolation containment and authenticated phone-bound linking source implemented and regression-tested. Migrations `0003_conversation_owner_scope` and `0004_channel_link_challenges` are tested on the disposable database but not applied to live trip data. User-facing linking still needs the remaining delivery-reconciliation/rollout gates and authenticated client-gateway integration; legacy binding review and native-device verification remain open. No automatic account relinking is allowed. See [isolation verification](VAYCA_IDENTITY_VERIFICATION.md).
- **Priority:** P0
- **Goal:** isolate WhatsApp users and all retained agent/media state.
- **Why:** S2–S4 permit bootstrap takeover or cross-scope state/object use.
- **Affected systems:** coordinator sender resolution, graph checkpoint config/resume, message schemas, attachment service/repository, mobile session cache.
- **Implementation approach:** allocate fresh unlinked sender identities; explicit authenticated account linking; server-owned conversation checkpoint namespace; reject external raw storage keys; authorized attachment IDs; clear principal caches on logout/401/account switch. Plan legacy checkpoint/binding migration with rollback.
- **Dependencies:** task 1; explicit approval before real-data migrations or channel relinking.
- **Acceptance criteria:** two users in same/different tenants cannot read or contaminate each other's state; same external thread string is isolated; first unknown phone never inherits existing trips; cache switch reveals no prior account data; own approved attachments still reprocess.

## 3. Make ingestion and replies restart-safe

- **Status (2026-09-06):** Postgres outbox, owner-ordered inbox and durable photo batches are implemented and tested locally. Source-message aliases share one job; capture/document/segment checkpoints survive restarts; batch completion and one summary intent commit together. Plan decisions, explicit memory/preferences, opt-out, Flow submissions, feedback and pending plan/memory/clarification prompts have atomic acknowledgements. Private messages, events and approval decisions queue with owner-only response retrieval and no external delivery authority. PostgreSQL checkpoint tests prove approval-resume recovery; uncertain executions return review without another provider call. Remaining multi-step trip/conversation command gaps are enumerated in the command verification document; media backup/restore and reconciliation of ambiguous provider outcomes remain open. Migrations `0005`–`0008` and worker rollout are not applied. See [delivery verification](VAYCA_DELIVERY_VERIFICATION.md), [inbox verification](VAYCA_INBOX_VERIFICATION.md), [photo verification](VAYCA_PHOTO_VERIFICATION.md), [command recovery](VAYCA_COMMAND_VERIFICATION.md), [private intake](VAYCA_PRIVATE_INTAKE_VERIFICATION.md) and [approval recovery](VAYCA_APPROVAL_VERIFICATION.md).
- **Priority:** P0
- **Goal:** every accepted message/batch reaches a visible outcome, once.
- **Photo assignment:** new/join/date choices pin their source and commit results with canonical writes; restart tests preserve the next photo, ownership and follow-up/home prompts without another assignment.
- **Greetings:** plain home questions and WhatsApp Flow invitation tokens commit with their exact reply; rollback/restart tests cover WhatsApp and private intake without marking an unseen prompt as asked.
- **Plan/research replies:** itinerary grants, researched options, interest answers and their exact text/CTA commit together; restart preserves the original link, rollback retains prior access, and concurrent preference/ownership changes reject stale results.
- **Trip selection:** button/number/clue selection is staged in the owned inbox and applied with its reply. Before-commit failures preserve the previous active trip; after-commit recovery preserves the new selection and any plan proposal. Concurrent selection/ownership changes fail closed. Release checks and operational proof are the next source slice; migrations, media restore and live delivery reconciliation remain rollout gates.
- **Why:** current durable receipt dedupe skips unfinished work; attachment reply timers are in memory.
- **Affected systems:** WebhookEvent, runtime, attachment batches, worker, outgoing messaging, private storage.
- **Implementation approach:** persist pending/processing/done/failed status, lease/attempt/retry; durable batch membership/completion; transactional reply outbox; separate receipt dedupe from work completion; persist media outside ephemeral containers. Reuse Postgres, no new queue service yet.
- **Dependencies:** task 2; approved additive migration and tested backup/restore.
- **Acceptance criteria:** crash after receipt/after extraction/before send/after provider acceptance recovers; duplicates do not duplicate trip items or notifications; all batch attachments are accounted for; permanent failure produces one actionable outcome; restart preserves records/media.

## 4. Establish blocking release checks and operational proof

- **Status (2026-09-06):** independent blocking Python/Postgres/editor CI and blocking redacted Gitleaks source are implemented; local checks pass. Monitor/migration arguments preserve the secret loader, verified with dummy-secret subprocess tests. GitHub execution/required checks, container/cloud smoke, readiness, full secret coverage and restore remain open. See [release verification](VAYCA_RELEASE_VERIFICATION.md).
- **Runtime follow-up:** staging/production startup rejects missing authority and fake observations; fake search/maps/execution and Console are not registered. The gateway secret is wired in source, with no new monitor authority. Deployment rejects demo mode and exports render variables. Readiness now checks database/current inbox-outbox columns, local storage and tenant-scoped completed worker polls; migration 0009 and live readiness rollout remain unapplied. Secret provisioning and remaining optional-provider coverage are still open.
- **Telemetry follow-up:** API/provider/worker logs now emit validated structured identifiers and outcomes, with raw URLs, payloads and exception text omitted. API/migration launchers preserve safe logging through startup; subprocess canary checks cover redaction and exit status. Cloud drains and deployed-process verification remain open.
- **Recovery follow-up:** native Postgres/media restore is proven on disposable local data, including owned attachments, checkpoints and uncertain delivery with no resend. Private local writes now sync directory entries and create new owner-only directories. Cloud persistence, real-data backup/restore and post-snapshot delivery reconciliation remain open. See [recovery proof](VAYCA_RECOVERY_VERIFICATION.md).
- **Deployment ordering:** sandbox bootstrap, migration completion and workload rollout now run in order; phase failures stop later writes. Namespace mismatch fails before kubectl, and render-only mode performs no cluster actions. Fake-kubectl subprocess cases and real local rendering pass; approved maintenance and live rollout remain gates.
- **Monitor dependencies:** the flight monitor shares only selected-flight construction with the API, no longer requiring weather/model/gateway credentials or local media storage. Tenant validation precedes resources and owned HTTP clients close on failure. Local provider/entrypoint tests pass; alternate flight-provider mounts and live provider checks remain open.
- **Priority:** P0
- **Goal:** make regressions and runtime misconfiguration visible before a pilot.
- **Why:** root CI omits Python; gitleaks is nonblocking; declared monitor secrets are not consumed under current command overrides.
- **Affected systems:** CI, Docker entrypoint, GKE monitor/migration, health/readiness, telemetry/runbook.
- **Implementation approach:** run Python unit/integration/editor checks with isolated DB, TS tests/typecheck, redacted secret scan; assert real-user mode rejects fake providers; test secret injection for each process; structured identifier-only logs; stage-local deployment smoke and restore test. Pin/reuse installed tools.
- **Dependencies:** tasks 1–3; operator approval for cloud changes; Xcode license acceptance by user for native QA.
- **Acceptance criteria:** checks block merges on failure; no production secret printed; monitor/migration consume intended test secret; readiness tests DB/worker/storage state; service restart and backup restore proven; provider-accepted and delivered statuses remain distinct.

## 5. Make the trip canonical and evidence-complete

- **Timezone follow-up (2026-09-07):** airport wall clocks now require one valid UTC instant; DST gaps/overlaps stay unresolved unless the source supplies an explicit offset. Extraction preserves departure/arrival positions and 24-hour clock evidence, and a model cannot replace an ambiguous visible departure with a guessed instant/date. Local regression coverage is added; screenshot-corpus accuracy, broader connection/date inference and live WhatsApp verification remain open.
- **Connection/grouping follow-up (2026-09-07):** undated legs require one matching prior flight with a positive connection gap no longer than 24 hours; competing candidates and unresolved DST clocks remain pending. Explicit arrival instants are preserved; otherwise only a unique positive flight duration under 24 hours supplies an inferred arrival date, including date-line crossings. Flight-number reuse no longer deduplicates without a segment date, and conflicting routes are distinct. Owned persistence tests cover unchanged existing records, restart-safe date/trip questions and cross-user isolation. These remain bounded inferences, not confirmed bookings; live WhatsApp and the approved screenshot corpus are still unverified.
- **Priority:** P1
- **Goal:** one correct trip across text, attachments and the itinerary link.
- **Why:** missing dates/legs and wrong selected trip destroy confidence before recommendations matter.
- **Affected systems:** TripItem/traveler/evidence schemas, reservation extraction, trip intake/context resolver, agenda, plan conversation/editor.
- **Implementation approach:** typed flight occurrence identity; source/inferred/confirmed field states; route/date continuity checks; one batch summary; scoped context pack; trip/item revisions; natural-language plan edits and same-link refresh. Store IANA zones, display local date-aware abbreviations.
- **Dependencies:** tasks 1–4; redacted user-approved screenshot corpus and reviewed migrations.
- **Acceptance criteria:** ≥95% critical flight fields correct on supported corpus; every photo accounted for; ambiguous trip/date asks one question; SEA→SFO separate trip test and multi-leg return-trip tests pass; DST/overnight tests pass; a lunch edit changes exactly one canonical revision and appears on reopened link.

## 6. Complete one real proactive flight-alert loop

- **Status (2026-09-16):** the local synthetic monitor -> transition -> outbox -> Console delivery loop is implemented and passed against a fresh PostgreSQL cluster. It covers timestamp-insensitive fingerprints, operational flight fields, atomic state/alert commits, `A -> B -> A` replay, provider unavailability, expiring-lease and callback fencing, concurrent polling, the delay/cancel/divert matrix, second-tenant isolation, opt-in/opt-out consent, and no external sends. The detailed execution contract and remaining live gates are in [flight change detection build order](codex/flight-change-detection-build-order.md).
- **Priority:** P1, required for the trustworthy single-trip milestone
- **Goal:** detect a material gate/delay/cancellation change and deliver one useful alert to the right opted-in traveler.
- **Why:** the synthetic monitor and delivery ledger are proven; the controlled pilot still needs provider evidence and approved-template delivery for closed messaging windows.
- **Affected systems:** monitor subscriptions/observations, flight normalization/cache, alert policy, outbox, WhatsApp adapter/status webhooks.
- **Implementation approach:** keep the local synthetic harness as the regression gate; due-job claims use expiring Postgres leases with stale-result fencing. Stages 6a–6d enforce provider freshness, ownership, quiet hours/cooldown, and send-time relevance. Stage 6e requires recent matching customer-inbound evidence for free-form WhatsApp alerts; closed windows require an approved template and fail closed until that path is implemented. Next verify one read-only provider pilot and approved-template mapping before authorizing live sends. Alerts remain transactional and replay-safe.
- **Dependencies:** task 5 plus real flight API access, notification opt-in and approved channel configuration. No paid/new-recipient sends without explicit authorization.
- **Acceptance criteria:** controlled flight update → canonical observation → alert → provider receipt; duplicate input yields one send; A→B→A change is not lost; stale outage reply admits uncertainty; correct local zone shown; record polling lag separately from delivery lag.

## 7. Deliver the calm Next/Today experience

- **Priority:** P1
- **Goal:** traveler sees what matters without reading a debug transcript.
- **Why:** current native home is past-photo-first, IDs leak into UX, several actions/empty states mislead.
- **Affected systems:** private itinerary view/chat presentation; later native home/trip/settings with canonical adapter.
- **Implementation approach:** one next event, material alert, compact today timeline, expandable bookings/source details; quick options and private CTA; remove false-success copy, fake stats and noop privacy actions. Existing paper/navy/cobalt/sand system; no new full web app.
- **Dependencies:** tasks 5–6; native identity migration plan and real device access before native cutover.
- **Acceptance criteria:** selected trip/date readable at glance; failures distinct from empty; save success only after durable commit; no raw IDs/IANA zone labels in normal copy; touch targets, screen reader, font scaling and small-device screenshots checked; offline data explicitly aged.

## 8. Add a bounded single-day replan

- **Priority:** P2
- **Goal:** “We're late and tired” safely simplifies today's plan.
- **Why:** this is differentiating only after the trip and fresh observations are trustworthy.
- **Affected systems:** item constraints, locations/travel duration, proposal validation, approval/revision history, editor/chat.
- **Implementation approach:** fixed/movable/unknown items, verified travel buffers/opening hours, model-produced small change set checked deterministically; preview/confirm/undo; no external reservation mutation.
- **Dependencies:** tasks 5–7; licensed place/routing information or explicit unknown travel times.
- **Acceptance criteria:** zero fixed booking changes without explicit authority; feasible time/geography; missing availability never presented as confirmed; stale revision rejected; undo restores Vayca-owned plan revision; malicious tool text cannot expand permissions.

## 9. Improve recommendation feasibility and conversation continuity

- **Goal:** suggest feasible options and ask a useful next question when evidence is missing, without making extra unbounded model calls.
- **Implementation:** enforce explicit maximum travel time before ranking; use verified one-way routing within the existing provider-call budget. Unknown route time is not a feasible match. Empty results explain missing evidence or an exceeded limit and never offer a nonexistent idea to add. Keep four current-chat context messages plus four other-owner-chat background messages; never let other chats crowd out the current conversation. Short greetings/acknowledgements use local responses and existing choices, not an extra classifier call.
- **Acceptance criteria:** a higher-rated but too-distant option is excluded; missing/unverified routing cannot pass the limit; the exact boundary and zero limit work; no-limit requests preserve existing behavior. A busy second chat cannot erase current-chat context; peer/tenant data remains excluded; bare yes/no never grants approval. The actual synthetic inbox/bot path must pass, not only helper tests.
- **Remaining:** measure recommendation acceptance and clarification recovery on a consented, labeled conversation set before claiming broader model-quality gains. Keep live model/provider testing opt-in; these deterministic fixtures do not prove live recommendation quality.
