# VAYCA security and privacy plan

2026-09-06 · Source baseline `cf449d0c1d17f1d7628033faf7eb82f596aa745d`. Read-only application review; no exploit against live users, credential rotation, migrations, deployment or permission changes performed. Product priority is distinct from vulnerability severity. Findings below are source-validated, not claims of observed compromise.

2026-09-12 plan update · VAYCA v1 is a consumer travel product for ordinary individual users and personal trips. It is not enterprise or corporate travel software at launch. The launch posture is global access with US processing and storage; no EU, India, or other local-residency promise is made. Enterprise support and healthcare/PHI handling are future, separately gated scopes.

## Release decision

Do not expose generic Python `/v1` endpoints directly to the internet, invite unrelated travelers to an unverified bootstrap account, or publish real camera-roll trips through the current raw-object projection. The narrow local phone-test proxy is a meaningful containment control; the checked-in GKE LoadBalancer does not establish the same boundary.

## Threat model

Protect private travel dates/locations, identities, phone/email addresses, booking codes, messages/photos, preferences, checkpoint state, external-send authority and provider spend. Ordinary users control text/media and may own another legitimate account; they do not control Meta signing keys or cloud IAM. External documents, sites, model output and tool responses are untrusted evidence, not instructions or authority.

Four separate entry boundaries need independent proof: Fastify bearer sessions; Python private service callers; HMAC-authenticated WhatsApp plus sender-to-user mapping; expiring itinerary editor capabilities. SQL tenant predicates cannot repair an unauthenticated identity. A document name is not permission to read its storage object. A phone sender is not proof of ownership of a pre-existing account.

## Product and compliance scope

VAYCA v1 protects consumer travel data: photos, EXIF/GPS metadata, dates, itineraries, messages, contact details, preferences, booking references and private-share capabilities. Consumer scope does not reduce the security requirement; it changes the customer and control model. Do not add enterprise administration, SSO/SCIM, organizational retention overrides or enterprise security claims to the v1 product surface.

Global access means that the default data plane, backups, logs, support access and model/provider processing are US-based and disclosed as such. A future `data_region` boundary may support regional planes, but VAYCA must reject a residency-dependent customer or contract until the complete regional stack is independently verified.

Build toward SOC 2 Type II readiness as an operational trust program, but do not call VAYCA SOC 2 certified or compliant before an independent report. Scope and claim language must be reviewed with the auditor. Use GDPR/UK GDPR, CCPA/CPRA, India DPDP and other applicable privacy requirements as the legal control matrix for global availability; these are obligations, not blanket certifications.

HIPAA, PHI, payment-card data and healthcare workflows are out of scope for v1. Do not market HIPAA compliance. A future healthcare release requires a separate product/data boundary, eligible vendors, business-associate agreements, risk analysis, access auditing and breach procedures. Enterprise travel is likewise a future expansion that requires both product security and enterprise controls before acceptance or marketing.

Complete a children's-privacy decision before public launch. If VAYCA is directed to children under 13 or knowingly collects their personal information, COPPA requires a separate notice, verifiable parental-consent, access/deletion, security and retention design. Otherwise set and enforce a reviewed minimum-age policy and do not market the service to children; recheck UK/EU children's rules with counsel for the global launch.

The engineering reference model is [Meta's Muse approach](https://research.meta.ai/blog/security-and-safety-for-ai-agents-our-approach-with-muse): untrusted model, deterministic policy authority, isolated credentials, bounded egress, provenance and human approval. VAYCA v1 has no shell, browser, booking, payment or autonomous irreversible side-effect capability, so a VM/eBPF sandbox is a future trigger—not a day-one dependency.

## AI data-improvement policy

Production consumer content is used for service delivery only by default. Content-free aggregate telemetry, structured quality outcomes, safety evaluations and explicit user feedback may support product improvement. Raw photos, messages, precise locations and identifiable itineraries are not used for model training or general product improvement by default.

Content improvement requires a separate, revocable user opt-in recorded with purpose, consent version and timestamp. A consented example must pass redaction/pseudonymization and human review before leaving the private quarantine path. Withdrawal removes pending examples and prevents future eligibility. If enterprise support is added later, both the customer tenant policy and the individual opt-in must allow the use.

Model/provider contracts and settings must disable unrelated provider training and retention for production content. `training_eligible` remains false unless the consent and redaction gates both pass. This is the production-learning path: improve from aggregate failures and deliberately curated examples, not silent reuse of private consumer travel data.

## Source-validated findings

### S1 — Private API authentication fails open

- **Severity / priority:** High / P0. High confidence, static trace.
- **Source:** `services/vayca-agent/src/vayca_agent/main.py:142–191`; `config.py:38–41`; `infra/kubernetes/base/agent-service.yaml:9–15`, `configmap.yaml:7–13`; secret-loader chain in `docker/entrypoint.sh:15–23`.
- **Scenario:** with `INTERNAL_API_KEY` absent, a remote caller who knows tenant/user/resource UUIDs supplies those headers and reaches private reads, messages or approval responses. The production manifest publishes HTTP directly and does not supply the key. Production mode validates UUID syntax, not identity.
- **Limits:** setting the key blocks uncredentialed callers; a private authenticating gateway could contain exposure but was not verified live. The local webhook-only proxy blocks generic `/v1` routes. No actual current internet compromise is asserted.
- **Fix:** fail startup/closed in real-user environments without service authentication; authenticate end users or restrict the service behind a trusted principal-injecting gateway that strips external identity headers. Publish only intended webhook/editor routes over TLS.
- **Proof:** no key + production cannot serve private routes; forged principal headers fail; two tenants cannot read/write/resume each other's resources even with valid individual sessions.

### S2 — First WhatsApp sender can claim an existing bootstrap user

- **Severity / priority:** High / P0. High confidence, static trace.
- **Source:** `main.py:231–240`; `services/coordinator.py:1393–1436,1460–1469`.
- **Scenario:** if configured `WHATSAPP_USER_ID` belongs to a user without a bound WhatsApp identity, the first legitimate sender is assigned that user. Meta correctly signs the attacker's real message; the attacker does not need a signing secret. Subsequent queries use the claimed owner's trips.
- **Limits:** requires an unbound configured candidate; subsequent senders normally get separate identities. A fresh empty candidate reduces initial data exposure but does not prove intended ownership.
- **Fix:** new sender always gets a new isolated identity. Existing-account linking requires an authenticated, expiring challenge or verified expected-phone binding.
- **Proof:** unknown phone messaging first never inherits existing records; correct account challenge succeeds once; replay, expired challenge, wrong account and concurrent first-sender attempts fail safely.

### S3 — Incoming storage keys bypass object ownership

- **Severity / priority:** Medium / P0 isolation gate. High confidence, static trace; exploitation requires API access and a learned valid object key.
- **Source:** `api/schemas.py:41–46`; `domain/messages.py:12–18`; `services/runtime.py:522–544`; `services/attachment_service.py:95–96,209–213`; `providers/storage.py:20–44`.
- **Scenario:** a caller able to submit messages supplies a known victim `storage_key`. Capture returns it unchanged, bypassing the newly generated scoped key. Extraction reads within the shared root and copies victim document-derived information into the caller's trip/reply.
- **Limits:** valid key must be learned; traversal protection works. Ordinary Meta attachment normalization supplies media IDs rather than arbitrary storage keys. Private service ingress containment reduces direct reachability but does not implement object authorization.
- **Fix:** reject external storage keys; accept an attachment ID resolved through an owner/tenant-authorized record. Enforce authorization before every object read, not just path containment.
- **Proof:** user A's key/attachment ID cannot be read by user B in same or different tenant; valid owned reprocessing works.

### S4 — Checkpoint identity is not tenant/user scoped

- **Severity / priority:** Medium / P0 isolation gate. Medium confidence in exact disclosure behavior; unscoped key is source-confirmed. Requires API access and a colliding existing thread identifier.
- **Source:** `main.py:476–482`; `services/runtime.py:132–134,1395–1402`; `graph/builder.py:97–102`; `graph/state.py:15–57`; `graph/nodes.py:30–54`.
- **Scenario:** caller chooses a thread ID already used by another principal. Shared checkpoint lookup uses only that string. Partial updates/error paths can retain other workflow fields; the API returns internal graph state, so contamination may become disclosure as well as corruption.
- **Limits:** trip and approval repository ownership checks exist; this report does not claim an unauthorized real booking. Exact retained fields under installed LangGraph need an adversarial two-principal regression beyond the existing suite.
- **Fix:** derive checkpoint key from authorized conversation + tenant + owner; verify ownership before invoke/resume; use minimal response DTOs; migrate/quarantine legacy checkpoint namespace.
- **Proof:** same external thread string for A/B produces disjoint checkpoints; forced load failure reveals no prior principal's actions/summary; approval resume cannot choose another owner's state.

### S5 — Public profile endpoints expose account email and tenant IDs

- **Severity / priority:** Medium / P0 before public traffic. High confidence.
- **Source:** `apps/api/src/store.ts:100–110`; `apps/api/src/server.ts:248–255,599–605,608–621`.
- **Scenario:** unauthenticated empty discovery query enumerates full user records, including actual registration emails; public author/profile responses do the same.
- **Limits:** password hashes are held separately and not returned. The class name DemoStore does not make real signup data public-safe.
- **Fix / proof:** one explicit public-profile projection; recursively assert every public route excludes email, tenant IDs, private settings and nonpublic account enumeration.

### S6 — Unlisted trips appear in public profile collections

- **Severity / priority:** Medium / P0 before publication. High confidence.
- **Source:** `apps/api/src/server.ts:173–197`; compare public-only filtering at `608–621`.
- **Scenario:** publish unlisted, then browse the owner's older `/v1/users/:username` routes; `visibility !== 'private'` reveals trip data/share slug.
- **Fix / proof:** all collections require public visibility; unlisted works only via direct share capability/identifier, never discovery/profile/feed. Test every collection, not only the newer public endpoint.

### S7 — Publication includes deselected evidence and precise metadata

- **Severity / priority:** Medium / P0 before publication. High confidence.
- **Source:** `packages/domain/src/index.ts:555–594`; `apps/api/src/server.ts:548–555,599–605`.
- **Scenario:** reconstruction stores all evidence IDs, photo URI and per-photo coordinates in days/stops. Publishing modifies the selection but returns the complete stored TripDraft, so deselected references and private metadata remain visible.
- **Limits:** device-local URIs may not expose image bytes remotely; metadata/reference disclosure is established, remote byte retrieval is deployment-dependent.
- **Fix / proof:** immutable approved public snapshot with selected derivatives only, no raw evidence/local URI/booking codes/fine-grained private coordinates. Apply on every public read and clone path; test deselected evidence with distinctive sentinels.

### S8 — Attachment URL guard misses private DNS destinations

- **Severity / priority:** Low / P1 defense-in-depth; contain with S1 now. High confidence in control gap, impact conditional on a reachable private HTTPS service and API URL control.
- **Source:** `services/vayca-agent/src/vayca_agent/services/attachment_service.py:105–118`.
- **Scenario:** URL hostname is not an IP literal, skips `is_global`, then resolves to a reachable private HTTPS target. Fetch happens before file classification.
- **Limits:** HTTPS/TLS verification, no redirects, 20-second timeout and 10 MB cap are present. Reachable internal TLS service and API access are prerequisites; no live SSRF tested.
- **Fix / proof:** prefer authenticated provider download APIs/allowlisted hosts. If general URLs remain, validate all resolved addresses and bind connection to validated destination; restrict egress. Test private DNS, mixed public/private answers and rebinding without touching real internal systems.

## Controls worth preserving

- WhatsApp raw-body HMAC-SHA256 and configured phone-number ID filter; Resend Svix verification; LoopMessage requires its shared Authorization token. These differ: a shared token is not a timestamped body signature (`channels/whatsapp.py`, `resend.py`, `loopmessage.py`).
- Python tenant-aware repository operations and composite tenant constraints; Fastify private trip ownership checks. Verify actual DB role/RLS rather than assuming application filters alone are enough.
- Two-hour itinerary grant: random secret, stored hash, expiry, owner lookup, in-transaction mutation revalidation; no-store/no-referrer/CSP/frame restrictions (`services/plans.py:244–284`, `api/itinerary.py:25–59,115–128`). It is intentionally an edit capability: forwarding it delegates editing until expiry/revocation.
- Bound attachment bytes, no redirects, storage-root containment; local OCR first; structured extraction and exact evidence quotes for preference proposals.
- Recommendations validate HTTPS source URLs against retrieved sources, use text rendering, limit options and search rate, and do not automatically book or edit (`services/recommendations.py:35–145`). A valid source URL does not independently verify every generated claim.
- Human approval/policy separation and simulated executor. Do not remove these gates when implementing external actions.

## Remaining security checklist and acceptance gates

| Gate                    | Work                                                                                                                            | Acceptance evidence                                                                                                                    |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Authentication/session  | Durable sessions/identity; recovery and revocation; principal-scoped mobile cache; per-account/IP login throttles               | Logout/account switch/offline reopening show no prior user's data; expired/revoked session fails; brute-force control tested           |
| Authorization           | Central resource access helper across trips/messages/preferences/evidence/tools/checkpoints; accepted membership only           | Route inventory exercised with same-tenant/different-user and different-tenant principals; raw SQL/admin roles separately tested       |
| Database                | Inspect deployed role grants, RLS if used, TLS and backup access                                                                | Real authenticated negative tests; service-role bypass documented; restore exercise, no claim that a schema alone proves RLS           |
| Webhooks/jobs           | Preserve signatures; receipt age policy where supported; reject invalid signature before work; recover durable pending receipts | Duplicate/delayed/out-of-order/crash-after-insert tests; one outcome, no permanently skipped unfinished receipt                        |
| API abuse               | Pydantic/Zod at every mutation, request limits before buffering, bounded per-sender/global parser/model work                    | Oversize/malformed/media timeout tests; quotas checked before spend; no raw exception/secret in response                               |
| Injection               | Treat external text as evidence; server-owned tool permissions and recipients; validate proposals independently                 | Adversarial document/site/tool text cannot change principal, read other trips, send to arbitrary recipient or bypass approval          |
| Tool policy             | Read-only vs Vayca-plan write vs external irreversible action                                                                   | Paid/cancel/booking requires exact revision/recipient/amount-bound approval; fake `requires_approval=false` never grants new authority |
| Secrets                 | Blocking redacted scanner, private env files, narrow IAM, versioned secret rotation                                             | No tracked credentials/client secret bundles; successful least-privilege startup; rotation runbook and invalidated old credential      |
| Dependency supply chain | Python + TS lock verification and vulnerability inventory; bounded parser processes                                             | Review exceptions with expiry; CI blocks critical exploitable dependencies; parser limits tested                                       |
| Transport/browser       | HTTPS deployment, no direct private origin, CSP, safe text/URLs, minimal CORS                                                   | Actual deployed headers/routes tested; no untrusted HTML injection; bearer grants never in logs/referrers                              |
| Incident response       | Kill switch for sends/extraction; credential revoke; scope audit; user notification process                                     | Tabletop compromised token and accidental share; document containment and recovery owner                                               |

No confirmed secret value was exposed by this audit. Tracked environment files are examples. Narrow current-source secret-pattern search found no matching filenames, but gitleaks is not installed locally and history-wide secret scanning was not completed. Do not infer that historical credentials are absent; run a redacted history scan before release and rotate confirmed exposures without placing values in tickets. CI includes a gitleaks action; verify its failure semantics and run a history-wide scan before release.

No confirmed SQL injection/XSS/CSRF exploit was established. Queries reviewed use bound values; editor uses bearer capabilities and textContent, reducing cookie-CSRF/HTML risks. This is not exhaustive proof for every route/dependency. Live IAM, DB roles/TLS/RLS, backups, cloud ingress, account approvals and production traffic were not inspected.

## Privacy lifecycle: product controls, not a policy checkbox

**Minimize collection.** Upcoming-trip import must work with selected confirmations; do not request the entire photo library to answer a flight question. Post-trip discovery is optional. Keep raw media private, avoid passport/payment collection, redact booking codes and passenger identifiers before generic web search. Send location/date/preference only when necessary; a map link shares location text when opened. Explain local OCR versus third-party fallback before processing sensitive documents.

**Proposed default retention, subject to product/privacy review:** delete successfully extracted raw attachment bytes 30 days after trip end unless user chooses to retain them; keep normalized itinerary until user deletion; keep content-free operational logs 30 days and aggregate metrics longer; redact/drop raw prompt/output logs by default. Failed imports need a short recoverable window, not indefinite accumulation. Backups need a documented expiration (proposed 30 days) and a deletion ledger replayed on restore. These are proposed policies, not existing guarantees or legal advice.

**User controls:** “What do you know about me?” shows confirmed preferences, provenance and correction/forget actions; separate views for trips, source documents, connected channels/accounts, notification consent and private-share grants. “Forget my seat preference” is not “delete my messages.” Current user-memory code makes that distinction; mobile Settings deletion buttons do not implement the promised lifecycle (`apps/mobile/app/settings.tsx`; `services/user_memory.py`).

**Deletion transaction:** mark account/trip inaccessible immediately → cancel scheduled jobs and pending notifications → revoke shares/channel tokens → delete canonical rows, owned objects, search material and checkpoints → record minimal tombstone for backup restore → tell user what was deleted and what expires later. Tenant-scoped deletion must not delete a shared member's independent records. Provide export first when requested.

**Encryption/access:** verify provider-managed disk/backups in deployment; HTTPS in transit; secret manager for credentials; minimal runtime DB role. Optional checkpoint encryption is not a substitute for tenant authorization. Do not log raw chat, phone, booking code, signed links or full provider payloads into general telemetry. Access to raw diagnostic evidence should be explicit, scoped, audited and short-lived.

## Verification scope

Standard source review used independent baseline, architecture and ingress passes, with root consolidation of eight findings. Coverage is partial: no exhaustive review of all dependency code, Git history or live deployment. Existing tests passed as listed in the product audit; they are not substitutes for the new adversarial acceptance cases above. The Codex Security scan is tracked separately as `90186b21-e895-4ae6-95e5-ed0c6546c967`; TAC access was reported not granted and does not certify the application.
