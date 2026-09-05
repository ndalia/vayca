# System overview

```text
Expo mobile
  -> Fastify /v1 API -> tenant-aware repository -> PostgreSQL/Drizzle (production)
        |                  |
        |                  +-> ObjectStore (S3-compatible / MinIO / memory)
        +-> JobQueue (Cloud Tasks / local) -> worker -> TripReconstructor (OpenAI / mock)
```

The mobile client receives public contracts only. It uses SecureStore for session material and SQLite for resumable import manifests. It requests upload URLs from the API, uploads derivatives directly to object storage, and polls durable reconstruction stages. Private source evidence is never exposed on public routes.

The first local demo uses stable in-memory fixtures so it can run without Postgres, MinIO, GCP, or OpenAI credentials. `packages/db` is ready for a Postgres-backed repository; all production IDs are UUID-compatible and every product table includes `tenant_id`.

## Main entities

`tenant -> user -> profile -> trips -> days -> stops -> media assets`; `reconstruction_jobs` and `import_sessions` attach to the same tenant/user/trip context. Public trips are derived views over explicitly published rows. A clone copies only public itinerary fields and stores attribution; it never copies private evidence.

## Current flow

1. User starts demo or magic-link entry.
2. Native permission explainer precedes library access.
3. Candidate discovery is metadata-only; manual picker is bounded at 120.
4. A tenant-owned import manifest records asset count/status in SQLite and API state.
5. Reconstruction is queued/polled by job ID and stage, then a tenant-owned draft is reviewed.
6. The user confirms gaps, selects visibility, and explicitly publishes.
7. Public trip reading is unauthenticated; save/follow/clone require an authenticated session.
