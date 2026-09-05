# VAYCA architecture decision

Status: mobile-first MVP, August 2026.

## Decision

Build the product as a pnpm/Turborepo monorepo with an Expo React Native app, Fastify `/v1` API, separate worker, Postgres/Drizzle persistence boundary, and provider-neutral AI, queue, object-storage, auth, and analytics interfaces. There is no separate web app in this phase.

The app can run entirely in demo mode using the API’s seeded in-memory repository and `MockTripReconstructor`. Expo web export is only a verification preview. A later promo site or web mode can consume `packages/contracts` and the same API without moving business logic into the client.

## Identity and tenant model

`tenantId` is first-class on users/profiles, trips, media evidence, imports, reconstruction jobs, saves, follows, idempotency records, and events. The current consumer default is one personal tenant per demo user (`tenant-neha`), while public discovery may read explicitly published data across tenants. Private mutations require the authenticated `userId` and tenant match. The database migration uses UUID columns; demo identifiers are stable opaque fixture IDs for readable local traces.

Every trip, day, stop, media asset, reconstruction job, import session, profile, and user has its own identifier. Evidence IDs point to media asset IDs; image URLs are separate display fields.

## Persistence strategy

`packages/db` contains the portable Drizzle PostgreSQL schema/migration. The local API currently uses an explicit in-memory repository to keep the first mobile demo credential-free. Replacing that repository with Drizzle repositories does not change the mobile contract or domain types.

## Deferred web

The future web phase should add a promo site and public trip/profile routes behind the existing API. It should not introduce a second business-data path or duplicate tenant authorization rules.
