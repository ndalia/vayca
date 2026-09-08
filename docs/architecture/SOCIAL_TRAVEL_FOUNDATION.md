# Social travel foundation

Status: implemented in the Python agent service (migrations `0013`–`0015`). This is the first secure vertical slice of VAYCA's social
travel loop; it is not a feed or a second persistence system.

## Canonical primitives

- `graph_entity_types`, `graph_relationship_types`, and `graph_dimensions` are
  tenant-scoped registries. A new category such as `SKIING` is registry data,
  not a new table or column.
- `graph_entities` and `graph_relationships` provide stable, provenance-bearing
  typed edges. Relationships use a tenant-scoped deterministic `dedupe_key` so
  concurrent retries cannot create duplicate edges.
- `people` is separate from `users`; a person may be a named traveler without an
  account. `user_person_links` records the verified account link.
- `signals` and `domain_events` are durable, tenant-scoped records for explicit
  behavior, inferred behavior, outbox consumers, and recommendation outcomes.
  Domain events accept tenant-scoped idempotency keys for replay-safe handlers.

## Share → claim → connect

1. `POST /v1/trips/{trip_id}/shares` creates an expiring, scoped capability.
   The response contains the raw token only inside the generated URL. The
   database stores only a SHA-256 token hash and a bounded preview.
2. `GET /v1/shares/{token}` is a read-only preview. It never consumes a claim,
   grants access, or reveals itinerary secrets.
3. `POST /v1/shares/{token}/claim` locks the grant, validates expiry/revocation,
   recipient binding, tenant, and max claims, then persists `trip_access`.
   Repeating the claim is idempotent.
4. `POST /v1/shares/{token}/join` additionally requires the `join` permission
   and creates a normal `trip_members` row. Sharing and joining are distinct.
5. `POST /v1/trips/{trip_id}/save` bookmarks without copying; `POST
   /v1/trips/{trip_id}/copy` creates a new owner-scoped trip and immutable
   `trip_lineage`. Shared copies omit booking identifiers and confirmation codes.
6. Friendship is explicit: create a `friend_request`, then accept or decline it.
   A share or claim never creates a friendship edge.

`GET /v1/capabilities` exposes the typed social capability catalog used by the
agent/API boundary. Handlers remain domain services; the agent does not bypass
authorization by calling repositories directly.

The public-channel allowlist exposes only the preview route. All mutations
require authenticated tenant/user context. The service returns the same
privacy-preserving unavailable response for missing, expired, revoked, or
exhausted tokens.

## What remains deliberately small

Postgres remains the source of truth. There is no graph database, vector store,
social feed, ranking system, or automatic booking. Recommendation traces and
agent telemetry continue to use the existing durable experience/recommendation
tables; the new `signals` and `domain_events` tables provide the missing
cross-feature primitives for future adapters.

Run the agent service checks with:

```bash
cd services/vayca-agent
PYTHONPATH=src ./.venv/bin/pytest -q
```
