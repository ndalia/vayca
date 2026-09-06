# VAYCA — full product audit and target-state roadmap

2026-09-06 · Audited baseline `cf449d0c1d17f1d7628033faf7eb82f596aa745d` · Audit/design only; no application rebuild, migration, credential changes or deployment.

Companion documents: [target architecture and domain migration](VAYCA_TARGET_ARCHITECTURE.md), [security/privacy remediation](VAYCA_SECURITY_PLAN.md), [dependency roadmap](VAYCA_ROADMAP.md), [sequential implementation tasks](VAYCA_NEXT_ACTIONS.md).

## Executive decision

Vayca has a promising **WhatsApp trip workbench**, not yet a dependable active-trip companion. It can ingest travel documents, assemble dated flight items, retain explicit preferences, answer selected flight/weather questions, and edit a private itinerary. The most valuable existing work is the durable Python domain and evidence/approval machinery—not the number of integrations.

The largest architectural problem is that the Expo photo-trip product and the WhatsApp active-trip agent are **different backends with different identity and state models**. The mobile API stores even newly registered accounts and trips in process-local maps. Meanwhile, the agent's durable webhook receipt can cause unfinished work to be skipped on retry, and its shipped monitor runner does not connect observations to notifications. More intelligence cannot compensate for these boundaries.

**Recommendation:** make Python/Postgres the canonical WhatsApp-first pilot backend, preserve useful native photo-discovery code, and connect native to that authority later. First ship one safe, restart-proof loop: import → one correct itinerary → contextual query/edit → sourced flight change → one verified notification. Freeze social discovery/follow/clone expansion, new channels, autonomous booking and infrastructure expansion.

Do not invite unrelated real travelers until the P0 isolation/publication and durability gates pass. This is not a claim that a live deployment has been compromised; the confirmed issues are in source and checked-in deployment paths.

## Scope, method and evidence limits

Inspected repository application structure, primary mobile screens, API routes/stores, Python runtime/coordinator/domain/service paths, channel/provider adapters, schemas, job/monitoring code, deployment configuration, CI and tests. Independent security baseline, architecture/configuration and Python-ingress reviews were consolidated into eight source-validated findings. References below are baseline-relative paths and line anchors; linked companion documents provide detailed scenarios and acceptance tests.

This is broad product/architecture coverage, **not an exhaustive line-by-line security certification of every dependency/file**. Native UI findings are source-based: the simulator inspection failed because Xcode's license has not been accepted. No fresh native screenshots, accessibility run, real WhatsApp exchange, live flight change, production IAM/RLS/backups, or current cloud deployment were verified. Historical user reports guided failure cases but are not presented as reproduced current bugs. No real user media or credentials are reproduced here.

### Fresh checks

| Check                                                                | Result                                         | What it proves / does not prove                                                                                                                |
| -------------------------------------------------------------------- | ---------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| Python `APP_ENV=test .venv/bin/pytest -q --tb=short`                 | 88 passed, 8 skipped                           | Unit/fake-provider paths; Postgres gate initially skipped                                                                                      |
| Same suite with dedicated `vayca_intake_test_0904` TEST_DATABASE_URL | **96 passed**                                  | Existing Postgres tests on disposable DB, not live DB, not all adversarial cases                                                               |
| `pnpm test`                                                          | **19 tests passed**: domain 8, config 2, API 9 | API uses in-memory fixtures; mobile and worker commands report **zero tests**                                                                  |
| `node --test services/vayca-agent/tests/editor_navigation.test.cjs`  | **5 passed**                                   | Link identity/reload, mismatch clearing, local clocks and map-link behavior in JS harness, not browser/device visual QA                        |
| Python Ruff over src/tests/scripts/evals                             | Passed                                         | Static lint, not strict mypy or security proof                                                                                                 |
| Direct installed `tsc --noEmit` for mobile and API                   | Passed                                         | These two projects typecheck                                                                                                                   |
| Root `pnpm typecheck`                                                | Blocked/failed wrapper gate                    | Registry package-manager signature verification unavailable under restricted network; direct checks above do not equal all-workspace typecheck |
| Turbo test orchestration                                             | Warning                                        | Current pnpm multi-document lockfile cannot be parsed by Turbo workspace resolver; tests still ran                                             |
| `xcrun simctl list devices booted`                                   | Blocked, Xcode license exit 69                 | No native runtime screenshots or device behavior proof                                                                                         |
| Build, bundle profiling, load test, real provider delivery           | Not run                                        | No latency/scale/production readiness claim                                                                                                    |

`tests/providers/test_live_integrations.py` uses `httpx.MockTransport`: its name does not mean live integration testing. `tests/integration/test_postgres_persistence.py:39–48` drops tables after tests; it must never target the live database. Root CI does not run the Python suite and allows secret-scan failure (`.github/workflows/ci.yml`).

## 1. Actual system map

```text
                         VAYCA today
                 ┌──────────────────────┐
Traveler photos →│ Expo native          │ → Fastify :4000
                 │ past-trip workflow   │       ↓
                 └──────────────────────┘   DemoStore Maps
                      no canonical bridge   fake upload URLs / poll-driven jobs
                                               ↛ real async TS worker

Traveler text/media → Meta WhatsApp / LoopMessage / Resend
                                  ↓
                    FastAPI :8000 + channel adapters
                      ├─ document capture → local OCR/AnyDoc → model fallback
                      ├─ query router → trip/memory/flight/weather/plans
                      ├─ coordinator → bounded LangGraph → policy/approval
                      └─ small private itinerary HTML editor
                                  ↓
                    Postgres rows + LangGraph checkpoints
                    local private attachment filesystem
                                  ↓
                 channel send adapters (real) / action executor (simulated)

Postgres monitoring subscriptions → separate polling runner → observations
                                                       ↛ complete alert delivery

marketing/ → isolated static public site (not the private product)
```

### Component assessment

| Component / evidence                                                                          | What it does                                                                               | Design judgment                                                                                          | Missing / improvement                                                                                                                   |
| --------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| Expo `apps/mobile/app`, `lib/media.ts:235–290`                                                | Photo permissions, candidate grouping, reconstruction review, publication, public profiles | Useful native evidence capture; wrong primary journey for upcoming travel                                | Add selected-confirmation entry first; trip-centric home; canonical API; real native tests                                              |
| Fastify `apps/api/src/server.ts:64–100`, `store.ts:55–66`                                     | Signup/login, sessions, drafts, social/public endpoints                                    | Reasonable ownership checks around an explicitly nondurable implementation                               | Replace runtime persistence through canonical service, not a new parallel DB; fix public projections now                                |
| TS import/worker `server.ts:278–312,429–440`, `apps/worker/src/index.ts:6–32`                 | Emits memory upload URLs; GET polling advances metadata reconstruction                     | Demonstration, not async production ingestion                                                            | No real upload verification/queue consumer; keep only useful deterministic algorithms                                                   |
| Shared packages                                                                               | Types, contracts, photo/time rules, auth/storage/queue/AI seams                            | Domain fixtures/tests valuable; placeholder transports create misleading readiness                       | `packages/queue/src/index.ts:27–33` and object-storage `64–76` throw; don't build every seam before a consumer exists                   |
| Python FastAPI `main.py:354–373,470–595`                                                      | Durable messaging/trip/tool/approval routes                                                | Most promising canonical API, but private identity boundary unsafe                                       | Fail closed; principal-bound routes; distinct read/write capability policy                                                              |
| Runtime/coordinator `services/runtime.py`, `coordinator.py`                                   | Normalizes ingress, routes queries, persists trip/evidence/learning and invokes graph      | Working vertical slices; 1,413/2,690-line orchestration files increase change risk                       | Extract only boundaries touched by identity/inbox/outbox work; no wholesale class rewrite                                               |
| LangGraph `graph/builder.py`, `nodes.py`, `agents/disruption.py:1–77`                         | Finite disruption→proposal→policy→approval→execution→response flow                         | Sensible bounded graph; core disruption classification is deterministic, not general concierge reasoning | Scope checkpoint identity, minimize returned state, improve general intent fallback; don't adopt another agent framework                |
| SQLAlchemy `db/models.py:104–778`, `repositories.py`                                          | Tenant-scoped trips/items/travelers/messages/preferences/actions/monitoring                | Richer than a toy schema; composite uniqueness/ownership patterns worth retaining                        | Durable jobs/delivery ledger, typed item metadata, canonical revision/provenance, deletion lifecycle                                    |
| WhatsApp `channels/whatsapp.py:83–178,278–369`                                                | Signed text/media intake, reply/list/CTA/Flow payloads, sends                              | Real adapter with useful native options                                                                  | Bootstrap linking flaw; no verified full receipt/window/notification policy loop; provider acceptance ≠ delivered                       |
| LoopMessage / Resend adapters                                                                 | Alternate channel normalization and sending                                                | Keep as adapters, not priority surfaces                                                                  | Resend incoming attachment ID becomes storage_key without runtime received-email download; don't call email import complete             |
| Attachments `services/attachment_service.py:86–142`, `local_extraction.py`                    | 10 MB bounded capture, local RapidOCR and AnyDoc, fallback extraction                      | Cost-aware, evidence-first direction                                                                     | Object ownership, DNS egress guard, parser resource limits; persistent objects and batch outcomes                                       |
| Trip intake / evidence                                                                        | Flight/traveler extraction, merge/split clarification, lexical document search             | Useful trip intelligence, not merely storing chat                                                        | Golden corpus across multi-leg/multi-trip/date ambiguity; each input photo reconciled, provenance per field                             |
| Flight/weather `services/flight.py`, `weather.py`, providers                                  | Typed observations, cache, normalized status/date data                                     | Real provider seams, clear unavailable errors in several paths                                           | Source freshness to every answer; avoid fake defaults; provider coverage/license gates                                                  |
| Maps/recommendations `static/itinerary/editor.js:49–88`, `services/recommendations.py:35–145` | Free location-only Google Maps links; sourced dining/activity options                      | Small useful slice; no invented booking success                                                          | Links are not geocoding/travel-time/open-hours data. Search and model calls are not free; source URL validity is not claim verification |
| Plans/editor `services/plans.py`, `plan_conversation.py`, `api/itinerary.py`                  | Owner-scoped agenda, edits, idempotent creation, expiring link                             | Strongest existing compact visual surface; no full web rebuild needed                                    | Preserve trip identity/revision everywhere; local-clock labels in all paths, easier zone chooser, conflict/undo                         |
| Preferences/learning `user_memory.py`, `conversation_learning.py`, `coordinator.py:1069–1178` | Explicit memory, proposed preferences requiring confirmation, telemetry                    | Conservative approach worth keeping; not training model weights                                          | Broader semantic intent and provenance UI; consent/deletion/expiry; no embeddings without measured need                                 |
| Monitoring `workers/monitor.py`, `scripts/run_monitor_worker.py:26–35`                        | Polls due subscriptions, records changed observations                                      | Useful skeleton, incomplete proactive product                                                            | Runner lacks on_change callback; no multi-tenant work claiming/delivery chain; fingerprints miss gates and repeat transitions           |
| Execution `providers/executor.py:9–35`                                                        | Simulated approval-controlled outcomes                                                     | Correctly safe for demo                                                                                  | Not a booking API, not cancellation support; keep external actions disabled                                                             |
| Observability `logging.py:9–28`, `telemetry.py`                                               | Audit-event CLI, allowlisted telemetry, basic logs                                         | Some useful query/model metadata, not full operational visibility                                        | Default formatter drops log `extra`; add correlated run/tool/job/delivery metrics, no raw PII                                           |
| Deployment `infra/`, Docker/Compose                                                           | TS Cloud Run intent, Python GKE intent, local stacks                                       | Too many deployment paths for current product maturity                                                   | Choose one; verify effective secrets per process; durable attachments/TLS/auth; no deployment inferred from manifests                   |
| CI/evals                                                                                      | TS checks, Python tests/evals runnable separately                                          | Good deterministic seeds, insufficient release coverage                                                  | Blocking Python/DB/migration/adversarial tests; native tests; real isolated channel smoke                                               |

No runtime MCP server/tool path was established as part of the application; installed developer connectors are not product integrations. Provider classes and hosted model tools are the current tool boundary.

## 2. Real traveler journeys

### A — New user: reach value before requesting a library

Mobile signup asks name, username, email and password then leads into camera-roll discovery (`(auth)/sign-in.tsx`, `import.tsx`). This sells a retrospective photo product to someone seeking help with an upcoming flight. Automatic scanning requires Full Access and ignores screenshots; manual selection is a distinct route. `lib/media.ts:168` currently disables network metadata retrieval, so iCloud-only metadata can be missing; do not assume earlier native fixes still apply.

WhatsApp has less friction and explicit home/preference prompts, but bootstrap identity must be fixed. Ideal first interaction: “Hi, I'm Vayca. Send your flight screenshots or confirmation.” After one complete batch: “I found two flights and your hotel. Is Seattle your home airport?” Ask only unresolved trip boundaries/dates that materially change the result. Preferences can wait until the first recommendation; no long survey.

**Magic target:** useful first itinerary within 60 seconds p95 after a supported batch finishes uploading, with one batch response and one concise unresolved question. This is a target to instrument, not a current measurement. Account linking, notification opt-in and local-vs-cloud extraction disclosure are distinct consent steps.

### B — Before travel: a sentence is intent, not a booking

“Seattle → Barcelona next Friday” should create/clarify a draft travel intention, resolve the date relative to sender time, and ask for actual flight details rather than inventing a flight. Today, flights/travelers/confirmation codes, basic plans and date-aware weather queries are partial; lodging/activity records exist but extraction and constraint coverage are narrower than the schema.

Missing: calendar import, robust email retrieval/account linking, travel-time estimates, verified check-in deadlines, ticket restrictions, visa/passport reminders and destination constraints. Defer legal/entry-rule advice beyond links to authoritative country/airline sources and user-confirmed citizenship/transit facts; do not infer nationality from a phone number or promise compliance. Forecasts outside provider horizon must be called unavailable, not silently replaced with today's weather.

First useful automatically maintained view: flights, hotel, missing arrival transport, one next decision and dates in local zones. Ask lodging only if it affects a request. Add calendar/email OAuth after screenshot/manual flows are reliable.

### C — Travel day: freshness and useful action beat fluent prose

Existing flight contracts include scheduled/estimated/actual times, terminal, gate, baggage and update timestamps. The response path does not consistently expose all these fields or freshness (`services/runtime.py:344–406`). It can select the first timed flight rather than the next upcoming segment when a query lacks explicit match; it retries the same provider directly on service failure rather than performing a genuine independent fallback.

| Information                  | Query/cache                                                     | Monitor/push policy                                                                                              |
| ---------------------------- | --------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Flight status, terminal/gate | Refresh on query with age/source; share public occurrence cache | Travel-window monitoring; push material gate/cancellation change to relevant traveler                            |
| Delay / connection risk      | Deterministic slack from verified estimates + buffers           | Push only when material schedule/connection impact changes; distinguish risk from airline's connection guarantee |
| Baggage / arrival            | Query baggage when available, arrival local time                | Useful arrival update, not endless estimates                                                                     |
| Airport arrival / boarding   | User-selected reminder and verified times                       | Check-in/departure reminder; no universal “24 hours” assumed for every airline/ticket                            |
| Traffic / alternate flights  | Missing trusted route/availability integration                  | Do not claim live traffic or bookable alternatives from search snippets                                          |
| Weather                      | Cached destination/date result inside forecast horizon          | Monitor only when it affects a scheduled outdoor plan, not every temperature change                              |

The first proactive slice should be **a gate/delay/cancellation update plus its consequence for this trip**, not generic daily weather spam. Source-to-user total lag includes provider update lag, polling interval, processing and channel delivery; measure all separately.

### D — During travel: protect the fixed dinner

“We woke up late and it's raining. Fix today” cannot yet be safely fulfilled end-to-end. Existing plan CRUD and deterministic dependency/slack analysis are useful building blocks (`services/impact_analysis.py`, `plans.py`). Missing verified opening hours, journey duration, participant constraints, energy preferences and a fixed/movable contract prevent reliable replanning. Free maps links do not fill those gaps.

First bounded outcome: keep the booked 7 PM dinner, suggest one indoor alternative and move/drop only Vayca-owned flexible activities after approval. Show a short before/after, one reason and undo. Unknown reservation policies remain unknown. Do not say a restaurant reservation changed when only an itinerary item changed.

### E — Group travel: shared state, not group-chat automation

TripMember, TripTraveler and TripItemTraveler already model different app members versus passengers (`db/models.py:305–418`), but table existence is not an invite/consent/permission flow. Normal trip retrieval remains owner-oriented. No complete group voting, role-based shared editing or per-traveler notification delivery is established.

Differentiator later: “Alex arrives at 4; Neha at 6; dinner stays at 8. Only Neha's airport transfer changed.” Start owner/editor/viewer invites, explicit acceptance and participant-targeted items. Keep personal booking codes/private preferences hidden from group members by default. Send an invite link through the requesting user; never message an arbitrary non-user just because a name/number appears in a screenshot. Voting and bill-splitting are not MVP requirements.

### F — After travel: useful memory, not a social network

Native camera-roll clustering, review, sentiment controls, publishing and cloning offer a retention seam, but persistence/publication defects block trust. The strongest retained value is “These are the places I loved and the pace that worked; use them next time,” not a feed. Some review sentiment changes are local only, and Save/Clone UI can show success after request failure (`app/review.tsx:128–148`; `app/trip/[id].tsx`).

Offer an optional five-minute post-trip review: reconcile visited vs planned, keep selected places, approve a preference update, create a sanitized shareable itinerary. No continuous camera-roll ingestion, automatic sensitive profiling or social ranking. Reusing a confirmed preference on the next trip is a retention signal; photo count is not.

## 3. Feature gap / priority matrix

Status is scoped to source-backed product capability, not production readiness. `EXISTS` means the narrow implementation exists; `PARTIAL` means important paths/gates are incomplete. V/D/C/R = user value, differentiation, engineering complexity, external dependency risk, each 1–5 (higher is more). Priority reflects frequency × failure severity × differentiation × feasibility; these are ordinal judgments, not a fabricated numeric ROI model. Dependency column names what must exist first. The four product bets below, not every matrix row, define the roadmap.

| Feature                                | Status               |   V |   D |   C |   R | Dependency                                            | Priority                    |
| -------------------------------------- | -------------------- | --: | --: | --: | --: | ----------------------------------------------------- | --------------------------- |
| Canonical trip across channels         | PARTIAL              |   5 |   5 |   4 |   2 | Identity + durable Python state                       | P0/P1                       |
| Editable itinerary                     | EXISTS               |   5 |   3 |   2 |   1 | Revision-safe plan service                            | P1 harden                   |
| Reservations / confirmations           | PARTIAL              |   5 |   4 |   3 |   2 | Evidence + typed status                               | P1                          |
| Flights / dated segments               | PARTIAL              |   5 |   4 |   3 |   4 | Provider coverage + occurrence identity               | P1                          |
| Hotel stays                            | PARTIAL              |   4 |   3 |   2 |   2 | Typed item extraction                                 | P1                          |
| Activities/manual plans                | EXISTS               |   4 |   3 |   2 |   1 | Canonical revisions                                   | P1 harden                   |
| Travelers per flight                   | PARTIAL              |   4 |   4 |   3 |   1 | Extracted evidence + participant links                | P1                          |
| Normalized locations                   | PARTIAL              |   4 |   3 |   3 |   3 | Verified geocoding/place identity                     | P2                          |
| Confirmation provenance                | PARTIAL              |   5 |   4 |   3 |   1 | Owned attachment/evidence                             | P1                          |
| Timezones/local clocks                 | PARTIAL              |   5 |   3 |   2 |   1 | UTC + local + IANA + DST tests                        | P1                          |
| Contextual conversation                | PARTIAL              |   5 |   5 |   3 |   2 | Trip resolver + small context pack                    | P1                          |
| Persistent trip context                | PARTIAL              |   5 |   4 |   3 |   1 | Scoped checkpoint/canonical state                     | P0                          |
| Read-only tool calling                 | EXISTS               |   5 |   2 |   2 |   3 | Provider auth/quotas                                  | P1 harden                   |
| Multi-step concierge reasoning         | PARTIAL              |   4 |   4 |   4 |   2 | Typed constraints + validation                        | P2                          |
| Clarification / uncertainty            | PARTIAL              |   5 |   4 |   3 |   1 | Evidence/date/trip confidence cases                   | P1                          |
| Structured outputs                     | EXISTS               |   5 |   2 |   2 |   2 | Pydantic validation                                   | Maintain                    |
| Citations / provenance                 | PARTIAL              |   5 |   4 |   3 |   2 | Field source/freshness                                | P1                          |
| Hallucination prevention               | PARTIAL              |   5 |   4 |   4 |   2 | Evidence + adversarial evals                          | P1                          |
| Durable webhook/batch/reply            | PARTIAL              |   5 |   3 |   3 |   1 | Inbox/lease/outbox                                    | P0                          |
| Flight monitoring                      | PARTIAL              |   5 |   4 |   3 |   4 | Durable worker + provider                             | P1                          |
| Weather monitoring                     | PARTIAL              |   3 |   3 |   3 |   3 | Activity relevance/freshness                          | P2                          |
| Gate/terminal change alert             | PARTIAL              |   5 |   4 |   3 |   4 | Change comparison + delivery                          | P1                          |
| Cancellation alert                     | PARTIAL              |   5 |   4 |   3 |   4 | Verified observation + delivery                       | P1                          |
| Connection risk                        | PARTIAL              |   5 |   5 |   3 |   4 | Flight estimates + buffers                            | P1 narrow                   |
| Reservation/check-in reminders         | PARTIAL              |   4 |   3 |   3 |   3 | Deadlines + consent/outbox                            | P1 narrow                   |
| Ticket deadlines                       | MISSING              |   4 |   3 |   3 |   3 | Verified ticket evidence                              | P2                          |
| Travel-time/leave-now alerts           | MISSING              |   5 |   4 |   4 |   4 | Location/routing + consent                            | P2                          |
| Itinerary conflicts                    | PARTIAL              |   5 |   4 |   3 |   2 | Times/dependencies                                    | P1/P2                       |
| Broad destination alerts               | SHOULD NOT BUILD YET |   3 |   2 |   4 |   5 | Authoritative regional coverage                       | P3                          |
| Replan temporal constraints            | PARTIAL              |   5 |   4 |   3 |   1 | Typed items + revisions                               | P2                          |
| Travel-duration/geographic feasibility | MISSING              |   5 |   4 |   4 |   4 | Routing/place evidence                                | P2                          |
| Verified opening hours                 | MISSING              |   4 |   3 |   3 |   4 | Place provider + freshness                            | P2                          |
| Fixed vs movable reservations          | PARTIAL              |   5 |   5 |   3 |   1 | Status/constraints                                    | P2                          |
| Weather-aware replan                   | MISSING              |   4 |   4 |   4 |   3 | Forecast + constraints                                | P2                          |
| Energy/pace-aware replan               | MISSING              |   4 |   5 |   3 |   1 | Explicit preferences                                  | P2                          |
| Global itinerary optimizer             | SHOULD NOT BUILD YET |   3 |   3 |   5 |   4 | Validated single-day replan                           | P3                          |
| WhatsApp text/media/options            | EXISTS               |   5 |   3 |   3 |   3 | Meta configuration + isolation                        | P0/P1 harden                |
| Generic carrier SMS                    | MISSING              |   3 |   1 |   3 |   4 | Carrier provider/consent/economics                    | P3                          |
| LoopMessage/iMessage sandbox           | PARTIAL              |   2 |   1 |   3 |   4 | Sandbox service availability                          | Maintain only               |
| Apple business messaging               | SHOULD NOT BUILD YET |   3 |   2 |   4 |   5 | Business access + supported UX                        | P3                          |
| Native push notifications              | MISSING              |   4 |   3 |   3 |   3 | Native identity/device tokens                         | P2 after outbox             |
| Email adapter / incoming attachments   | PARTIAL              |   4 |   3 |   3 |   3 | Received-email download + sender link                 | P2                          |
| Screenshots / PDFs import              | EXISTS               |   5 |   4 |   3 |   2 | Resource bounds + batch recovery                      | P1 harden                   |
| Calendar import                        | MISSING              |   3 |   2 |   3 |   4 | OAuth/scopes/conflict rules                           | P3                          |
| Forwarded confirmations                | PARTIAL              |   5 |   4 |   3 |   3 | Email/media extraction + ownership                    | P1 screenshot; P2 email     |
| Manual entry/natural edits             | EXISTS               |   5 |   3 |   2 |   1 | Scoped plans + deterministic checks                   | P1 harden                   |
| Shared trip/member invitations         | PARTIAL              |   4 |   5 |   4 |   2 | Accepted membership/roles                             | P2                          |
| Group planning/voting                  | SHOULD NOT BUILD YET |   3 |   3 |   4 |   2 | Shared state first                                    | P3                          |
| Private shareable itinerary            | EXISTS               |   5 |   3 |   2 |   1 | Capability hygiene/revisions                          | P1 harden                   |
| Safe public itinerary                  | PARTIAL              |   3 |   2 |   3 |   1 | Public projection                                     | P0 containment; P2 product  |
| Clone itinerary                        | PARTIAL              |   2 |   2 |   2 |   1 | Projection + real persistence                         | P3                          |
| Friends' recommendations               | SHOULD NOT BUILD YET |   3 |   3 |   3 |   2 | Consent + shared place records                        | P3                          |
| Food preferences                       | PARTIAL              |   4 |   3 |   2 |   1 | Explicit confirmed memory                             | P1 narrow                   |
| Budget preference                      | PARTIAL              |   4 |   3 |   2 |   2 | Explicit budget/currency                              | P2                          |
| Pace / interests                       | PARTIAL              |   4 |   4 |   2 |   1 | Short contextual questions                            | P1/P2                       |
| Accessibility preferences              | MISSING              |   5 |   4 |   3 |   3 | Explicit sensitive-data consent + verified venue data | P2, never infer             |
| Hotel / airline preferences            | PARTIAL              |   3 |   3 |   2 |   1 | Typed confirmed preference schema                     | P2                          |
| Previous-behavior learning             | PARTIAL              |   3 |   4 |   3 |   2 | User review, provenance, deletion                     | P2                          |
| Source-checked restaurant options      | EXISTS               |   4 |   3 |   2 |   3 | Web search/model access                               | Maintain; no booking claims |
| Reservation-page handoff               | EXISTS               |   4 |   2 |   1 |   3 | Retrieved verified URL                                | Maintain                    |
| Live availability / booking execution  | SHOULD NOT BUILD YET |   4 |   3 |   5 |   5 | Partner approval + action policy                      | P3                          |
| Export/delete/retention controls       | MISSING              |   5 |   3 |   3 |   2 | Data lifecycle + backups                              | P1, honest UI P0            |
| User-visible memory review             | PARTIAL              |   4 |   4 |   2 |   1 | Confirmed preference store                            | P1                          |
| Notification delivery diagnostics      | MISSING              |   5 |   3 |   3 |   3 | Outbox + status callbacks                             | P1                          |

## 4. The four magic moments to earn

1. **“You only explain it once.”** Send four screenshots; Vayca accounts for all four, reconstructs the correct dated legs/passengers and asks only about one real ambiguity. Subsequent chat and the link refer to the same trip. This combines existing intake, evidence and editor strengths.
2. **“It noticed the change that mattered.”** A gate/arrival change becomes a compact sourced explanation of what changed for this traveler, delivered once. This closes the most valuable missing loop; generic weather notifications do not.
3. **“Make today easier.”** One message yields a feasible small replan that preserves fixed reservations and is easy to accept/undo. This is where preference and trip intelligence become differentiation, after reliable facts exist.
4. **“We stay coordinated without forwarding everything.”** Accepted members receive only their relevant changes; the shared day stays consistent while personal travel data stays private. Build after single-traveler trust, not as a prerequisite.

Post-trip memory supports these moments by making the next trip easier. It does not need a separate social-network bet.

## 5. Agent architecture assessment

The system is **not one giant prompt or an uncontrolled recursive swarm**. It already separates SQL state, bounded graph state, provider adapters, deterministic impact/policy and structured model tasks. Preserve this. `agents/disruption.py` is explicitly deterministic; the graph is a disruption workflow, not a universal natural-language planner. The user-facing “No itinerary disruption requiring action found” symptom follows naturally when a normal question misses specialized query handlers and falls into a disruption-oriented responder (`runtime.py:120–134`, graph response path). Test routing intent and conversation context before adding a bigger model.

| Concern            | Current finding                                                                                       | Recommended boundary                                                                                                   |
| ------------------ | ----------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Reasoning vs state | Models parse/propose; SQL holds facts, but two product runtimes disagree                              | One canonical trip; proposals never become facts without schema/evidence/revision checks                               |
| Memory vs history  | Explicit preferences and scoped lexical evidence exist; conversation metadata holds pending proposals | Structured preferences + selected evidence; history is a source, not canonical itinerary                               |
| Context selection  | Specialized phrase/route heuristics plus selected-trip state                                          | Typed intent + candidate trips; route/date cues; short clarification when ambiguous; small context pack                |
| Tool permissions   | Read tools and simulated writes separated; generic private ingress weak                               | Principal-bound tool context, server-owned recipient, explicit external-action allowlist; model flags cannot authorize |
| Determinism        | UTC validation, dependency slack, IDs, policy and evidence quote checks exist                         | Keep dates/freshness/retries/idempotency/authorization/cost counters outside LLM                                       |
| Schemas            | Pydantic/Zod and structured responses exist; broad metadata and raw casts remain                      | Type high-risk item/action fields; reject malformed boundary inputs rather than trusting prompt prose                  |
| Background work    | Monitor and in-process batch timers separate from chat                                                | Durable leases and outbox; no requirement for user to keep screen open                                                 |
| Injection          | Source-matched URLs/quoted memory evidence helpful, but not full semantic safety proof                | Malicious document/tool text cannot expand resource scope, tool set or recipients; test data exfiltration attempts     |
| Idempotency        | DB uniqueness and plan-content hash protect some writes                                               | Durable pending work + provider send reconciliation; receipt existence alone is insufficient                           |
| Context volume     | Bounded graph keys/IDs; not everything in full history                                                | Cap evidence bytes/items; short summaries with provenance; re-retrieve changed state                                   |

Recommended flow: verified message → recoverable inbox → scoped intent/trip resolution → relevant context/fresh reads → structured proposal → deterministic policy/revision validation → canonical transaction/outbox → concise reply + scheduled follow-up only with consent. [Detailed architecture](VAYCA_TARGET_ARCHITECTURE.md).

## 6. Security and privacy conclusions

Eight distinct source findings: fail-open private auth; first-sender bootstrap takeover; unowned attachment key; unscoped checkpoint; public emails; unlisted enumeration; public raw evidence; private-DNS attachment fetch. Two are High severity, five Medium and one Low after accounting for access/key/target prerequisites. Full scenarios, prerequisites, counterevidence and tests are in [security plan](VAYCA_SECURITY_PLAN.md). No secrets or real user data appear in these reports.

Also fix mobile principal cache cleanup and misleading deletion controls. React Query's module-level client uses unscoped `['trips']`/profile keys while logout resets only workflow/session state (`app/_layout.tsx`, `(tabs)/trips.tsx`, `settings.tsx`); another account can see stale prior-user cached content until refreshed. This is a source-backed client isolation risk, not a reproduced device exploit.

Do not blindly add RLS and declare success. Verify deployed roles and test authenticated principals; service-role bypass is a separate authority. Apply minimization/retention/deletion to raw media, extracted text, checkpoints, preferences, logs and backups together. “Forget a preference” does not mean “delete all source messages.” Sensitive passport/payment/location collection should remain out of scope unless a concrete feature needs it.

## 7. UI/UX audit and redesign plan

The product is not primarily suffering from generic shadcn dashboards. Native uses an editorial/photo-workbench layout; the itinerary uses a small timeline with native HTML controls. The problem is **hierarchy and truthfulness**: oversized explanatory copy, internal IDs, always-empty/static states and success messages disconnected from durable results. Several native colors are green/terracotta (`(tabs)/_layout.tsx`, `candidates.tsx`, `profile/[username].tsx`) despite the repository's paper/navy/cobalt/sand rule. Consolidate existing tokens, not a new design system.

All visual judgments below are source-based hypotheses until real small-device/screenshots and accessibility checks pass. Responsive behavior and contrast cannot be certified from style declarations alone.

| Screen                   | Current problem                                                                                                | Desired structure; remove / add                                                                                                       | Mobile and state considerations                                                                     | Priority                 |
| ------------------------ | -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- | ------------------------ |
| Sign-in/onboarding       | Four fields and photo-first funnel; upcoming-trip value delayed                                                | One start action: send/import confirmation; remove social username as first-value requirement; add linked-account/consent explanation | Keyboard/autofill, recoverable auth errors, no permission prompt before intent                      | P1                       |
| Home                     | Static private workbench hero and “Nothing here yet” regardless of trip state                                  | Active/next trip at top; one next event + add trip; remove debug IDs/static empty claims                                              | Loading/error/empty are distinct; cached trip age offline                                           | P1                       |
| Import                   | Full-library route dominates; network metadata disabled; upcoming screenshots distinct                         | “Upcoming confirmation” vs optional “Past trip from photos”; progress/cancel, recoverable permission path                             | Limited-access selection remains useful; iCloud test; avoid forced full access for one image        | P1                       |
| Candidates               | Many metadata/GPS counts and reorder arrows before value                                                       | Destination/date/photo preview; one “Use this trip”; advanced regrouping secondary                                                    | Virtualize when many; accessible radio state; preserve selections on retry                          | P2                       |
| Reconstruction           | GET advances stages; keep-screen-open copy; polling lifecycle                                                  | Durable server stage and resume from trip list; remove fake progress as success proof                                                 | Background/reopen/offline/resume; no overlapping polls; announce material progress only             | P0/P1                    |
| Review                   | IDs dominate; Looks right and Leave unknown both call confirmStop; sentiment local-only                        | One real unresolved question, explicit unknown state; persist edit outcome; remove “review complete” after unconfirmed failure        | Optimistic updates need rollback/retry; image labels and screen-reader grouping                     | P1                       |
| Publish                  | Full public model leaks; selection is not privacy projection                                                   | Private default; safe preview of exact derivative; remove public promise until secure                                                 | Explicit share scope/revoke and cancellation; no raw-media upload surprise                          | P0                       |
| Trips                    | Saved tab fixture filter; map rendering all items; errors as empty                                             | Upcoming / Past / Drafts simple list; remove fake Saved entry; add status and date                                                    | Principal query keys, pagination when needed, empty vs unavailable distinction                      | P1                       |
| Trip detail              | Long photo evidence before actionable travel info; public links route via private ID; save/clone false success | Next, Today, expandable Bookings/details; contextual question bar; remove IDs and false-success catches                               | Correct public/private identity; 44pt targets, font scale, timezones per segment                    | P1                       |
| Discover                 | Public-first distraction; per-keystroke search; public trip navigation bug                                     | Freeze/hide from primary nav during active-trip pilot; no new ranking/feed                                                            | If retained, debounce/errors/pagination and correct public slug navigation                          | P2 maintenance           |
| Profile / You            | Fake zero stats/debug identity; social follow prominence                                                       | Preferences, connected accounts, privacy, notifications; remove fake metrics                                                          | Sensitive controls clearly scoped; query purge on account switch                                    | P1                       |
| Saved                    | Hardcoded empty screen despite API save support                                                                | Remove until real persisted list is wired; no placeholder promise                                                                     | Show successful save only after server result                                                       | P1 honesty; P3 expansion |
| Settings                 | Noop permission/delete rows and unsupported deletion claim                                                     | Functional OS permission link; memory/export/delete/disconnect controls with real lifecycle; disable unavailable claims               | Confirmation, progress, rollback/help; destructive scope explicit                                   | P0 honesty/P1 lifecycle  |
| Private itinerary editor | Better compact expandable cards; timezone form still asks America/…; two-hour link lifetime                    | Keep timeline/details/dialog; add Next/material alert, friendly zone picker, source age and change summary                            | Refresh on return already tested; expiry/revoke explicit; dialog focus/zoom/touch device QA pending | P1                       |
| WhatsApp conversation    | Phrase misses can route to disruption boilerplate; multiple response paths and long text                       | One batch summary, short contextual options, “View plan” CTA; consumer progress and meaningful error                                  | No raw tool names; native buttons/lists for choices; no demand for exact “open itinerary” words     | P1                       |
| Marketing                | Separate static story from product capability                                                                  | Align claims to supported pilot, remove implied autonomous/live guarantees                                                            | Keep private itinerary tokens/API secrets out of public assets                                      | P1 copy gate             |

### Simplest information architecture

Native primary navigation: **Trips · You**. Trips defaults to the active/next trip, then upcoming and past. “Ask Vayca” is contextual inside the trip, not a separate blank chatbot competing with Trips. Add a global assistant entry only if cross-trip queries justify it. No Explore tab in the focused pilot; no standalone bookings/travelers tabs until content volume warrants them.

Within a trip: **Overview with Today timeline**, expandable **Bookings**, and **People** only for a shared trip. The private editor is a constrained version of that trip view, not a new web app. WhatsApp is a conversation surface over the same state.

```text
Barcelona                         Sep 10–16
Travel day · Updated 2 min ago

NEXT  SEA → BCN · Flight AA123
      6:15 PM PDT → 1:10 PM CEST +1
      Gate S12 changed → S14       [Details]

TODAY
3:15 PM  Leave for airport         [source/assumption]
6:15 PM  Flight                    [expand]

[View bookings]       [People, when relevant]
Ask Vayca: “Make tonight easier…”
```

Example values above are illustrative, not an actual flight. Show a real alert above Next only when it changes what the traveler should do. On quiet days show the plan, not empty alert cards or ornamental dashboards. Dates/local zones, whitespace and concise typography matter more than generated hero art.

### Chat and link presentation

Use “I found 3 flights for 2 travelers. One date needs your confirmation.” Follow with two named trip choices when needed, not “Reply 1 or 2” without context. For a long operation: “I'm putting those four confirmations together…”; then one final result. For tools: “Checking your Seattle flight…”; never surface function names or graph status.

Use existing WhatsApp CTA/list/reply-button support for choices and the private itinerary link. Flow support is an optional structured form, not a general arbitrary-card renderer; do not build a Flow just to show two options. Meta's own example demonstrates interactive list-message payloads ([Meta Postman reference](https://www.postman.com/meta/whatsapp-business-platform/request/0v36tbh/send-reply-to-list-message)). Keep plain-text fallback. Do not claim the current account has an approved Flow/template without a live account check.

An expiring edit link is not a public social preview. Its secret currently travels in the fragment and is removed into sessionStorage; link-preview bots cannot use that fragment. Prefer a neutral “Your Vayca itinerary” preview/CTA to publishing private trip details for prettier unfurls. Give a public preview only after explicit sanitized publication.

## 8. Proactive UX policy

| Severity  | Examples / threshold                                                                             | Surface                                  | Suppression / action                                                                                             |
| --------- | ------------------------------------------------------------------------------------------------ | ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| INFO      | Minor estimate shift with no consequence, refreshed weather                                      | Background state only                    | No message; retain latest sourced fact                                                                           |
| USEFUL    | Check-in opens, tomorrow overview, arrival baggage info                                          | In-trip card; optional digest/push later | Respect quiet hours/digest; cancel obsolete reminders                                                            |
| IMPORTANT | Gate changes near departure, meaningful delay affects pickup, rain threatens booked outdoor plan | In-trip + opted-in WhatsApp/push         | One deduped explanation, consequence and useful next action; cooldown repeated updates                           |
| URGENT    | Verified cancellation or materially risky imminent connection                                    | In-trip + eligible urgent channel        | Explicit urgent opt-in/quiet-hour policy; never bypass provider rules; disclose verification age and uncertainty |

Rules: no notification without an eligible recipient and relevant trip item; don't send to every tenant member. Coalesce related changes, update/retract superseded alerts, stop after cancellation/trip end and let users mute a trip. A→B→A is a real transition, not a duplicate forever. Don't label general recommendations urgent. No automatic paid fallback channel.

Channel send policy must check current provider window/template/opt-in rules at execution time, not only when scheduling. These rules and prices can change; template/account eligibility is a release gate requiring live verification, not inferred from installed SDK support.

## 9. Reliability findings

1. **Receipt dedupe can lose work.** `runtime.py:177–194` records a webhook before processing and immediately returns duplicate if receipt exists. A crash after commit is not retried to completion. Add durable processing state/lease; preserve existing unique receipt constraint.
2. **Attachment batches/replies live in process memory.** `_queue_attachment_reply`/`_flush_attachment_reply` (`runtime.py:609–672`) use maps/timers. Restart/multiple replicas can split or lose a batch; input accounting and output need a durable batch ledger.
3. **Proactive delivery is not connected.** `scripts/run_monitor_worker.py:26–35` passes no on_change callback. Polling observations is not notification delivery.
4. **Monitoring misses or suppresses changes.** `fingerprint_for_observation` omits gate/terminal/baggage and specific estimated fields (`workers/monitor.py`); repository uniqueness on `(tenant_id, subscription_id, fingerprint)` dedupes against all historical observations (`db/repositories.py:1347–1380`). Reversion A→B→A can be lost. Compare adjacent observation state and dedupe transitions/delivery separately.
5. **No multi-worker due-job lease.** `list_due_monitoring` reads ordered due rows without claim lock (`repositories.py:1327–1344`); multiple workers can duplicate provider calls. Use row-level leases/skip-locked with expiry, bounded attempts and retry schedule.
6. **Freshness lost at presentation.** Provider models carry timestamps; some runtime replies omit retrieval age or show UTC instead of traveler-local labels. Cache keys/TTLs are useful but not truth guarantees. Flight TTL based on UTC midnight of travel date is only an approximation of time-to-flight; select by actual departure instant when available.
7. **Fallback is not necessarily independent.** Flight query service failure invokes the same provider again (`runtime.py:344–406`). Distinguish bounded retry, stale-cache fallback and independent provider fallback. Stale state must say when last checked, never “on time” by default.
8. **Operational state may disappear.** TS Maps always evaporate on restart; Python container attachments lack a declared durable object volume. Monitoring/migration command overrides bypass secret-file loader. Readiness claims need effective consumer checks.

Existing HTTP timeouts/retries, normalization, unique constraints, approval idempotency and plan content hashes should remain. Add maximum retry budget with jitter and a failed-work state/operator retry; a separate circuit-breaker framework is unnecessary until sustained provider failures/volume justify it. Retain last-known-good observations with explicit stale status; do not convert provider errors into empty successful answers.

## 10. Observability, costs and performance

### Minimal observability

Keep Postgres audit events initially. Add one correlated run ID across ingress receipt, attachment batch, selected trip/revision, intent, model/prompt version, tool calls, validation, state change, outbox and receipt. Log IDs/status/timing, not raw phone/message/photo/document. Record tool source, retrieved_at, cache hit, input/output tokens and failure category. Link operator evidence only through authenticated short-lived access. Current logger format ignores extra fields (`logging.py:9–28`), so structured correlation needs an actual JSON formatter or explicit structured sink.

Operator view needs: oldest pending job, failed batches, unresolved outgoing sends, provider freshness/error rate, p50/p95 reply latency, cost per active trip, clarification/mis-selection rate, and alert useful/dismissed feedback. A timeline “received → parsed → selected trip → saved revision → provider accepted → delivered” should explain “I got no response” without querying raw personal history. LangSmith is optional and off by default; do not enable raw-content tracing as the first telemetry fix.

### Model/task budget

| Task             | Current / target approach                                                                    | Budget and optimization                                                                                                                                             |
| ---------------- | -------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Deterministic    | Auth, trip ownership, local clocks, known-flight status formatting, cache/dedupe/constraints | Zero model calls; do not send whole itinerary to answer one time                                                                                                    |
| Low reasoning    | Local OCR/AnyDoc, schema extraction/classification                                           | Local first; bounded small model only on missing/ambiguous evidence; tenant-scoped content-hash/extractor-version cache                                             |
| Medium reasoning | Contextual travel answer, three sourced restaurant options                                   | Small context pack, one needed read/search; reuse recent observation; existing recommendations max 1 web tool call, 1,500 output tokens and five searches/user/hour |
| Higher reasoning | One-day constraint-aware replan                                                              | Escalate only on actual constraint complexity; bounded proposal tokens/turns; deterministic feasibility and approval afterward                                      |

No measured dollar savings can be honestly assigned without a token/tool ledger. Eliminating the same-provider duplicate retry removes one request on that failure path; cached identical attachment reprocessing can avoid its repeated extraction/model call after authorization. Recommendation limits are good but global per-user/day extraction/spend limits are missing. CPU OCR also costs memory/compute and can starve the API; parser isolation and bounded concurrency are reliability requirements, not mere optimization.

Monthly cost model: active travelers × (imports × extraction cost + questions × reasoning/search cost + monitored flight-hours × polls/hour × flight-call cost + eligible outbound messages × current channel rate) + hosting/storage. Measure unit counts first; do not promise millions of users on a free sandbox. Open-Meteo's free endpoint is **non-commercial**, rate-limited and has no uptime guarantee; commercial licensing must be settled before a commercial rollout ([official pricing](https://open-meteo.com/en/pricing)). OpenTable requires approved partner access ([official docs](https://docs.opentable.com/)). No paid service/account change was made in this audit.

### Highest-impact performance work

- Move extraction out of webhook request latency and bound worker concurrency; durable ACK after accepted receipt, not after all model work.
- Bound public/private query results and caches. `services/cache.py` has no maximum entries and lazy per-key expiry; arbitrary new keys accumulate. Existing flight/location cache data is public and can be shared, but user evidence/preferences cannot.
- Postgres has useful tenant/date/conversation/monitor indexes (`db/models.py`). Evidence search builds `to_tsvector` over scoped JSON excerpts at query time (`repositories.py:542–580`); fine for a pilot, benchmark before adding an indexed evidence table. Do not assert N+1 fixes without query counts/EXPLAIN.
- Large camera-roll scans use page/batch reads but retain many photo objects and candidates in memory; minimize representatives and virtualize long native lists. Test 10k+ library fixtures, iCloud assets and low-memory devices before claiming native scale.
- Native public search lacks debounce; several ScrollView/map lists eagerly render all rows. Fix measured list/search bottlenecks before bundle splitting or a new frontend framework.
- Synchronous password hashing in Fastify can block its loop (`store.ts`); it is another reason not to expand bespoke in-memory auth into production. API client lacks request cancellation/timeout (`lib/api.ts`); distinguish slow/offline from empty.

No production QPS, bundle byte budget or latency baseline was measured. Set initial pilot targets: non-tool trip read p95 <500 ms, useful text response p95 <5 s, supported import completion p95 <60 s after upload. Tune only after traces show which boundary dominates.

## 11. Code quality and testing strategy

Refactor for violated boundaries, not line count. Runtime/coordinator are large and mix ingestion, persistence, formatting and send orchestration. Extract durable inbox/outbox and context selection while touching those flows; don't split every method into a new service. Typed metadata for flight occurrence, fixed constraints and notification intent reduces repeated dictionary guessing. Remove legacy routes only after public callers are inventoried. Keep working deterministic rules and tests.

Documentation needs an “implemented / demo / planned” distinction. Root architecture promises queue/storage boundaries that currently throw or advance through GET polling. Test names and successful zero-test tasks overstate readiness. The eval ambiguity case uses a local conditional rather than real extraction behavior, and fake graph privacy evals do not prove DB isolation (`evals/run.py`, `tests/evals/test_scenarios.py`). Avoid adding more mocked green checks instead of boundary tests.

### Test pyramid tied to traveler trust

| Layer                     | High-value checks                                                                                                              | Release evidence                                                                                                  |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------- |
| Deterministic unit        | Flight occurrence/date/timezone/DST, route continuity, fixed/movable feasibility, provenance/unknowns, alert diff/cooldown     | Redacted golden cases incl. SEA→SFO separate trip and multi-leg return; no silent merge or invented date          |
| Domain/provider contracts | Malformed/timezone/outage/partial provider responses, exact source URLs, stale-cache behavior, OCR unsupported/corrupt files   | MockTransport is labeled contract testing; typed failure not fake certainty                                       |
| Real Postgres integration | Authenticated same/different-tenant reads/writes/checkpoints/attachments, inbox leases, concurrent edits, delete cascade       | Disposable DB only; two principal sessions; service-role limitations explicit                                     |
| Fault/recovery            | Crash at each receipt→extract→commit→send boundary, replay/out-of-order/A→B→A, timeout after provider acceptance               | No lost accepted work, no duplicate side effects; uncertain send reconciled before retry                          |
| Security/adversarial      | Malicious evidence instructing exfiltration, forged owner/thread/storage IDs, public-projection sentinels, quota/parser limits | All reject/contain; no external write or other-user context                                                       |
| Thin end-to-end           | Real opted-in test phone sends supported batch, asks contextual question, edits plan, receives controlled change               | Exact canonical trip revision and delivery receipt; no unrelated recipients; explicitly authorized provider costs |
| Native/UI                 | Login switch, import permission modes, iCloud, background/resume, public link, keyboard/font scale/VoiceOver/offline           | Actual Expo screenshots/device interaction; API build alone not sufficient                                        |

Critical scenarios: delayed flight updates state and relevant alert; rain replan does not move fixed dinner; A cannot read B; malicious source cannot issue tool authority; duplicate webhook produces one reply; provider outage gives stale/unavailable caveat. Add these to CI in increasing boundary depth. Keep one real opt-in smoke path outside every-PR paid tests, with budget and cleanup controls.

## 12. Scorecard

Scores reflect **active-trip consumer readiness**, not effort invested or code elegance. No area gets an 8 without end-to-end evidence.

| Area                | /10 | Why below 8                                                                                                           |
| ------------------- | --: | --------------------------------------------------------------------------------------------------------------------- |
| Product usefulness  |   5 | Useful WhatsApp import/query/editor slice; wrong-trip/fallback and durability risks undermine reliance                |
| Travel intelligence |   5 | Segments/travelers/evidence exist; fixed constraints, complete lodging/transport and freshness integration incomplete |
| Agent architecture  |   6 | Good separation and bounded graph; context routing/checkpoint authority and durable orchestration incomplete          |
| Proactive behavior  |   2 | Monitor records observations but shipped path lacks complete delivered-alert loop                                     |
| Personalization     |   4 | Conservative confirmed preferences/learning; narrow intent/schema and little evidence of future-trip reuse            |
| Reliability         |   3 | Receipt/restart/batch gaps; nondurable mobile; provider defaults/config inconsistencies                               |
| Security            |   3 | Verified auth/bootstrap/object/checkpoint/publication defects; no production authorization proof                      |
| Privacy             |   3 | Local-first evidence and grant hygiene good; publication leak and deletion/retention missing                          |
| UI design           |   5 | Editorial/native and compact itinerary potential; brand drift, debug text, inconsistent hierarchy; visual QA blocked  |
| UX                  |   4 | Long copy, false success/empty states, exact-phrase fallback; upcoming-trip journey not unified                       |
| Mobile readiness    |   3 | Native source/typecheck exists; backend demo persistence, no mobile tests and no fresh device gate                    |
| Code quality        |   6 | Domain helpers/tests solid; large coordinators, placeholder seams, metadata/route duplication affect velocity         |
| Observability       |   4 | Some allowlisted audit/token events; no complete run/job/delivery timeline and structured log extras lost             |
| Testing             |   5 | 96 Python + 19 TS + 5 editor tests pass; weak CI linkage, no native tests, live/adversarial gaps                      |
| Performance         |   4 | Basic batching/cache/indexes; no measurements, parser/request coupling and unbounded caches/lists                     |
| Scalability         |   3 | In-memory/mobile state, single-tenant runner/no leases, local media and unverified deploy paths                       |

## 13. Critical issue register

| Priority | Issue / evidence                                                    | Required outcome                                                                    |
| -------- | ------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| P0       | S1–S4 private authority/bootstrap/object/checkpoint defects         | Authenticated, isolated principals through every storage/state boundary             |
| P0       | S5–S7 public projections/unlisted/email leakage                     | Contain public reads; publish only approved derivatives                             |
| P0       | DemoStore real signup/trip data loss, `apps/api/src/store.ts:55–66` | No real-user durability promise on memory maps; canonical migration/export path     |
| P0       | Receipt dedupe + in-memory batch loss, `runtime.py:177–194,609–672` | Restart-safe accepted work and reply outcome                                        |
| P0       | False success and privacy claims, mobile trip/settings/review       | Honest status; disable unsupported actions; never hide failed save                  |
| P1       | No delivered proactive loop; incomplete fingerprints/leases         | Controlled gate/delay update → one correct delivered alert                          |
| P1       | Provider freshness/default fake and UTC response inconsistency      | Real-user config fails safely; sourced age and local labels everywhere              |
| P1       | Ambiguous/missing trip data and context routing                     | Golden corpus, one clarification, complete batch accounting and same canonical link |
| P1       | Container media/secret-loader/TLS deployment gaps                   | One verified deployment path; durable storage; effective settings smoke             |
| P1       | Python CI, secret scan, account cache/delete/retention gaps         | Blocking checks and working privacy lifecycle                                       |
| P1       | S8/private-DNS fetch and parser/model admission limits              | Restricted egress, owned downloads, bounded expensive processing                    |
| P2       | Constraint-aware one-day replan; typed locations                    | Protect fixed bookings; feasible changes + undo                                     |
| P2       | Native canonical bridge and small-group roles                       | One authority, explicit invites, participant-specific disclosure/sends              |
| P2       | Structured operator timeline/performance tuning                     | Measured latency/cost/failures before infrastructure expansion                      |
| P3       | Social discovery/clone, new SMS/iMessage, calendar/email breadth    | Build only after validated demand; maintain existing adapters minimally             |
| P3       | Booking/payment/advanced optimizer                                  | Partner and approval/reconciliation gates; no speculative integrations              |

P0 means immediate containment/fix before broad use, not a severity claim that every item is a critical remote exploit. Product backlog is sequentialized in [next actions](VAYCA_NEXT_ACTIONS.md).

## What Vayca Should Become

In 6–12 months, Vayca should serve a traveler with several flights, reservations and people to coordinate who already carries confirmations in messaging/email. Its primary job is **maintaining a trustworthy current trip**, not answering every travel question on earth.

The traveler sends information once through WhatsApp, can glance at the same trip in native or the private link, and makes changes conversationally. Vayca remembers only approved preferences, checks relevant facts, explains uncertainty and notices changes with consequences. It stays quiet otherwise. Group members join deliberately and see only their slice. Post-trip review saves reusable places/preferences rather than launching a social feed.

Differentiation comes from continuity: correct identity of trip/segment/person, evidence-backed state, useful proactive changes and constraint-safe replanning. Users keep it because it reduces travel-day vigilance and repeated explanation; they recommend it when it catches a meaningful issue or makes a tiring day easier without breaking a booking.

Cut the assumption that adding more channel/provider APIs makes the agent trustworthy. Cut automatic bookings before read/propose/delivery reliability. Cut the parallel mobile data authority and social-first home, but preserve useful native discovery, existing Postgres domain services, local OCR, schema validation and small itinerary editor.

## Shortest realistic path and first milestone

**First: a trustworthy single-trip WhatsApp pilot.** Close isolation/publication boundaries, make receipt/batch/reply durable, reconcile all confirmed trip evidence into one revision, then prove one actual flight-change delivery. Use the existing Python service and adapters; no framework rewrite, new web app or Kubernetes project. Local testing is fine for the interactive import/edit loop; unattended monitoring requires an always-on, verified deployment—not a laptop tunnel presumed permanent.

Milestone demonstration: two isolated test users; one sends four supported confirmations; one correct trip summary and clarification; contextual weather/flight question; lunch edit appears on the same link; restart; duplicate replay; controlled gate/delay observation; exactly one relevant, sourced notification and receipt. A failed provider or expired link yields a helpful, honest error. Only then expand to replanning or unrelated real travelers. The milestone is **recommended, not implemented in this audit**.

## North star

**Give Vayca your trip once. It keeps the right people, plans and verified facts in sync, tells you only what materially matters, and never changes a booking or exposes your travel without the right permission.**

1. **One durable truth:** 100% accepted supported inputs accounted for; chat/editor/native resolve the same trip revision; zero accepted-work loss in restart/replay tests.
2. **Earned certainty:** 100% time-sensitive claims have source and retrieval age; unknown/conflicting facts stay visibly uncertain; ≥95% critical flight-field accuracy on the supported corpus before pilot expansion.
3. **Useful proactivity:** zero duplicate alerts under replay; ≥90% pilot alerts rated useful; measure total observation-to-delivery lag and never equate provider acceptance with delivery.
4. **Easy, safe changes:** ≥95% unambiguous one-message plan edits succeed; 100% fixed bookings preserved without explicit authority; every Vayca-owned replan has a reviewable change and undo path.
5. **Private by default:** zero cross-principal disclosures in release tests; explicit consent for new recipients/shares; export/deletion/retention works across rows, objects, checkpoints and backups with documented deadlines.
