# Data model

All application records have UUID IDs, timestamps, and `tenant_id`. Composite
foreign keys keep child records in the same tenant as their parent.

| Record                                                | Purpose                                                    | Important invariants                                                                |
| ----------------------------------------------------- | ---------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `tenants`                                             | Account boundary                                           | `slug` is unique.                                                                   |
| `users`                                               | Tenant-owned person                                        | Trip access is owner or explicit member.                                            |
| `channel_identities`                                  | Provider identity such as a WhatsApp phone                 | Unique per tenant/provider/channel/external identity and linked to one user.        |
| `conversations`, `messages`                           | Normalized channel history                                 | Conversation links the sender identity; messages retain the external sender number. |
| `trips`, `trip_members`                               | Itinerary ownership                                        | Owner and membership use tenant-aware foreign keys.                                 |
| `trip_items`                                          | Flight, hotel, dining, rental, and other itinerary records | Aware timestamps and valid windows.                                                 |
| `trip_dependencies`                                   | Explicit timing/relationship edges                         | Non-negative buffers; source and target stay in the trip/tenant.                    |
| `external_events`                                     | Provider event envelope                                    | Unique `(tenant_id, source_provider, external_event_id)`.                           |
| `proposed_actions`                                    | Reviewable graph recommendations                           | Unique tenant-scoped idempotency key; target is tenant-scoped.                      |
| `approvals`                                           | Human decision                                             | One approval per action; pending → approved/rejected once.                          |
| `execution_records`                                   | Idempotent effect record                                   | Unique `(tenant_id, idempotency_key)`; simulated MVP result.                        |
| `audit_logs`                                          | Decision/effect history                                    | Tenant-scoped actor/entity references.                                              |
| `webhook_events`                                      | Delivery idempotency                                       | Unique `(tenant_id, provider, webhook_id)`.                                         |
| `monitoring_subscriptions`, `monitoring_observations` | Async provider polling                                     | Due subscriptions and fingerprinted material observations.                          |

`preferences` and `travel_policies` are tenant-owned extension points. The
initial Alembic migration creates application tables only. LangGraph's
`AsyncPostgresSaver.setup()` creates and upgrades checkpoint tables separately.

Raw attachment bytes are kept behind the storage provider boundary. Extraction
returns typed evidence with a source reference; an inferred reservation field
is not treated as confirmed without evidence. Cross-tenant lookups return no
record or a scoped error, never a row from another tenant.
