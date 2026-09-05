# Leaving Supabase

The current mobile/API domain does not use `supabase-js`, Supabase Edge Functions, Realtime, or generated REST. The production storage adapter is S3-compatible and the database boundary is ordinary Postgres/Drizzle. This keeps a future move from Supabase-hosted Postgres to Cloud SQL or another Postgres provider configuration-only.

1. Provision the optional Cloud SQL module with Terraform and private networking.
2. Apply the Drizzle migrations and migrate Better Auth tables with standard `pg_dump`/`pg_restore` or logical replication.
3. Copy private and published object prefixes to the new S3-compatible endpoint.
4. Compare table row counts, constraints, tenant-scoped representative queries, public slug reads, and private reads for two tenants.
5. Change the server-only `DATABASE_URL` and object-storage endpoint through Secret Manager/configuration.
6. Keep the old database/object store read-only during a short dual-read validation window, then cut over API traffic.

Rollback is a configuration revert while the old database and object prefixes remain intact. Minimize downtime with logical replication, a write pause for final sync, checksum/row-count validation, and a canary API revision. No mobile or web business-data code should change for the provider move.
