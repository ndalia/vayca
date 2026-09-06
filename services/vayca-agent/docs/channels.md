# Channels and webhooks

The channel contract is `send(OutboundMessage) -> SendResult`. The graph and
coordinator send normalized messages; provider adapters do authentication and
normalization, not travel reasoning.

## Local and outbound channels

- `ConsoleChannelAdapter` is always available and is used by the Chicago demo.
- `LoopMessageChannelAdapter` sends iMessage/SMS/RCS through the configured API
  key and preserves a bounded passthrough value.
- `WhatsAppChannelAdapter` uses Meta's Cloud API directly for signed inbound
  messages, authenticated media download, and text replies.
- `ResendChannelAdapter` sends email with an idempotency key. Received email
  webhooks are metadata-only until explicit content retrieval.

## Webhooks

`POST /webhooks/loopmessage` requires the configured authorization token and a
delivery ID (`webhook_id`, `delivery_id`, or `message_id`).

`GET /webhooks/whatsapp` handles Meta's verification challenge. Signed events
arrive at `POST /webhooks/whatsapp`; configure `WHATSAPP_ACCESS_TOKEN`,
`WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`,
`WHATSAPP_TENANT_ID`, and `WHATSAPP_USER_ID`. The tenant is server-configured;
the user setting is retained for compatibility, not sender ownership.

After signature verification, the adapter uses Meta's sender phone (`from`) as
the external identity. The service creates or reuses one `ChannelIdentity` and
tenant-scoped `User` for that number before persisting the message, so a second
WhatsApp sender cannot read the first sender's trips. Unknown senders receive
dedicated users; they never inherit `WHATSAPP_USER_ID` or its trips.

### Explicit account linking (source implemented; rollout pending)

After migration `0004_channel_link_challenges`, a trusted authenticated gateway
can call `POST /v1/channel-links/whatsapp` with `{"expected_phone":"+15555550123"}`,
the internal API key, and authenticated tenant/user headers. The internal key
is mandatory even in development. Never expose it in mobile clients. The user
must already exist in this Python service's tenant; mobile/Fastify account IDs
must not be silently mapped into it.

The response contains a `message` to send from that phone to the configured
WhatsApp number. It expires after ten minutes and is single-use. Only the signed
Meta webhook redeems it; `/v1/messages` cannot. Store only its hash, never log or
share the command, and do not cache the response (`Cache-Control: no-store`).
Linking receipts redact the code, including copies in multi-message payloads.

Existing foreign or ownerless bindings, and ambiguous legacy `+` aliases, are
refused. Sending an ordinary message first creates a dedicated WhatsApp account;
linking that number to another existing account then requires a separately
reviewed transfer workflow. This endpoint does not merge accounts or move trips.
Successful redemption, its receipt and its confirmation outbox intent commit
atomically. A tenant-scoped delivery worker can recover the confirmation after
restart and retry proven connection failures. Provider acceptance remains
distinct from delivery/read callbacks. Ambiguous timeouts are not automatically
resent. Migration `0005`, worker rollout and remaining task 3 reliability gates
must be approved/verified before enabling user-facing linking.

`POST /webhooks/resend` verifies the exact raw body with Svix headers through
Resend's verifier and requires `svix-id`. Both routes normalize an envelope,
persist the delivery before graph work, and deduplicate provider delivery IDs.
For the persistence-backed runtime, verified channel messages commit a durable
inbox job and return queued status; the inbox worker processes them separately.
Photos join a persisted owner/channel/thread batch with a five-second quiet
window, saved extraction checkpoints, and one summary outbox intent. All member
jobs must finish or fail before the summary is queued. Different provider
delivery IDs for the same owned source message share one job and do not add
another photo to the batch. Migrations through `0008` and the matching worker
are required; neither has been rolled out to live data here.
Private `POST /v1/messages` also queues a durable job and returns a private
`status_url`. `GET /v1/message-jobs/{work_id}` requires the same authenticated
tenant/owner and returns its saved response. Its channel, provider and recipient
are server-owned: a private request cannot send to WhatsApp or another external
channel by supplying a phone number. Use verified webhooks for channel intake.
Private attachment intake accepts owned attachment IDs only. A receipt alone
must not be interpreted as completed work.

Private `/v1/*` routes additionally require the configured
`X-Internal-API-Key`; outside development/test a missing key fails closed.
Webhook authentication is independent of
that internal key. Production identity comes from authenticated request
headers/claims, not a body-supplied owner.
