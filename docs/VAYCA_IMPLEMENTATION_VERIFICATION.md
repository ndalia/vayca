# Task 1 implementation verification — 2026-09-06

## Outcome

Implemented the first containment slice for S1, S5, S6 and S7. Full release verification is **blocked**, not declared fixed in production: native screenshots require the user to accept the Xcode license, and no cloud manifest or running service was changed. The Fix Finding skill requires reporting those proof gaps rather than closing the release gate.

## Boundary and changes

- `services/vayca-agent/src/vayca_agent/main.py`: the shared private-route guard rejects absent/blank service keys outside development/test with 503; wrong request keys return 401. Verified gateway calls still work. Independently authenticated webhooks and itinerary grants are not routed through this guard. Caller UUID headers are trusted only behind this service boundary; user-level gateway identity enforcement remains a separate requirement.
- `packages/domain/src/index.ts`: explicit public profile/itinerary field allowlists; no private owner/tenant/profile IDs, emails, raw evidence, coordinates, map points, local URIs or media. Clones are rebuilt from this same safe projection with new ownership and empty evidence.
- `apps/api/src/store.ts` and `server.ts`: public snapshots captured at publish time, reused by all public surfaces; later private edits do not silently update a shared snapshot. Unlisted trips are absent from collections but directly readable. Profiles with no public trips are absent from discovery/profile lookup. Republish replaces the snapshot; private/unpublish revokes public reads.
- Mobile discover/profile/trip consumers use the smaller public contract and public lookup navigation. Publish uses a versioned request key so a later publish cannot replay the first snapshot. The screen explicitly offers text-only public sharing. Owner photo selections are preserved privately.
- `infra/kubernetes/base/agent-service.yaml`: checked-in origin is now ClusterIP. `docs/DEPLOY_GCP.md` describes private port-forward checks and the separately required route-restricted HTTPS gateway. Applying this to an existing LoadBalancer requires deployment approval and coordinated gateway setup.

This uses the existing in-memory mobile backend store, not a new durable publication database. Restart durability and canonical backend unification remain roadmap work. Free-form itinerary/profile text is intentionally public: the publisher must review it. Public raw-photo attempts return 409 rather than pretending a safe derivative exists.

## Verification, in order

1. **Syntax/types/build:** `pnpm typecheck` passed across 14 packages; `pnpm build` passed all three build tasks (API, worker, Expo web preview). Initial build checks caught conflicting Metro/Node relative-import rules; keeping the projection in the existing domain module resolved them. This export is not native-device proof.
2. **Security triggers:** new API regressions cover all seven public surfaces, private sentinel exclusion, unlisted collections/direct lookup, frozen snapshots, clone sanitization, photo rejection without mutation, hidden profiles, republish and revocation. Python pre-patch reproduction failed six missing/blank-key cases (including actual unauthenticated 200 reads); after the guard all cases pass across private endpoints and `/api` aliases.
3. **Legitimate controls:** owner/tenant private retrieval and reconstruction tests pass; correct gateway-key reads pass; valid signed Meta webhook and challenge pass even in production settings without an internal key. Existing LoopMessage, Resend and editor checks pass. No live provider message was sent.
4. **Nearest suites:** `pnpm test` passed 21 tests (11 API, 8 domain, 2 config). Mobile/worker test commands currently contain zero tests, not native coverage. `APP_ENV=test .venv/bin/pytest -q --tb=short` passed 96 with 8 database tests skipped; rerun with the verified disposable `vayca_intake_test_0904` database passed **104/104**. `node --test services/vayca-agent/tests/editor_navigation.test.cjs` passed **5/5**. No production data was used.
5. **Style:** focused Ruff format/check, changed-file Prettier and `git diff --check` pass. Root `pnpm format:check` fails on 61 existing/unrelated files including `.venv` dependencies; no bulk formatting was performed.
6. **Independent review:** a fresh read-only reviewer traced the affected routes/callers and found the fixed-key republish regression; after the versioned-key change, its API reproduction confirmed updated snapshots and private revocation. No remaining concrete in-scope bypass reported. This was one review cycle, not a full new audit.

## Outstanding gates and next work

- `xcrun simctl list devices available` is blocked by the unaccepted Xcode license. User must review/accept it before native Expo screenshots can verify these consumer changes.
- No deployment, migration, account linking, credential update, paid API call or recipient send was performed. Live WhatsApp behavior and deployed-origin reachability remain unverified.
- Trusted public media derivatives are deliberately unavailable; text-only sharing is the containment fallback.
- Next roadmap slice is task 2: sender/account identity, checkpoints and attachment ownership. Tasks 2–8 are not implemented by this patch.
