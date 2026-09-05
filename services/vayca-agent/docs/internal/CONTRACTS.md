# Contracts

## Identity and state

- IDs are UUIDs internally. `tenant_id` is mandatory on canonical business records.
- `User`: tenant, display name, timezone, optional home airport.
- `Trip`: tenant, owner, members, dates, timezone, status.
- `TripItem`: common relational travel fields plus validated JSON metadata.
- `TripDependency`: source, target, relationship, optional buffer.
- `ExternalEvent`: unique `(source_provider, external_event_id)`, payload, processing status, and graph thread ID.
- `ProposedAction`, `Approval`, `ExecutionRecord`, and `AuditLog` preserve decisions and idempotent effects.

## Messaging

- `IncomingEnvelope` normalizes provider, channel, external message/thread IDs, sender, recipients, text, attachments, timestamp, and metadata.
- `OutboundMessage` contains channel, recipient, optional thread/reply IDs, text, attachments, and metadata.
- `ChannelAdapter.send(message) -> SendResult` is the only outbound channel contract.
- Webhook adapters parse and authenticate payloads; they never perform travel reasoning.

## Providers and models

- Flight, weather, search, maps, storage, and execution are async protocols selected by configuration.
- Fake flight/weather/search providers and local storage are required. Optional live adapters never block startup when unconfigured.
- Model roles are `planner`, `fast`, `extractor`, and `research`; role configuration is a provider-prefixed model string passed to `init_chat_model`.

## Graph state

Checkpoint state contains request, tenant/user/conversation/trip/event/message IDs; entrypoint and intent; relevant/affected item IDs; proposed action IDs; approval ID/response; response text; and bounded errors. Canonical objects are loaded from repositories per node.

## Service seams

- `ImpactAnalysisService`: deterministic traversal from changed item to candidate impacts.
- `PolicyEngine`: typed allow/approval decision; paid, flight-change, and cancellation actions require approval in MVP.
- `ActionExecutor`: simulated execution with caller-provided idempotency key.
- `ReservationExtractor`: typed output; no inferred field is treated as confirmed without evidence.

## API

- `GET /health`
- `POST /v1/messages`
- `POST /v1/events`
- `GET /v1/trips/{trip_id}`
- `POST /v1/approvals/{approval_id}/respond`
- `POST /webhooks/loopmessage`
- `POST /webhooks/resend`

Private development endpoints require `X-Internal-API-Key` when configured. Future product auth maps authenticated tenant/user claims server-side.

