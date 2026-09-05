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
`WHATSAPP_TENANT_ID`, and `WHATSAPP_USER_ID`. The last two are trusted
server-side ownership, never values accepted from Meta's request body.

After signature verification, the adapter uses Meta's sender phone (`from`) as
the external identity. The service creates or reuses one `ChannelIdentity` and
tenant-scoped `User` for that number before persisting the message, so a second
WhatsApp sender cannot read the first sender's trips. Keep the configured
`WHATSAPP_USER_ID` only as the bootstrap owner for the first sender.

`POST /webhooks/resend` verifies the exact raw body with Svix headers through
Resend's verifier and requires `svix-id`. Both routes normalize an envelope,
persist the delivery before graph work, and return a normal duplicate result
for a previously accepted delivery.

Private `/v1/*` routes additionally require the configured
`X-Internal-API-Key` when one is set. Webhook authentication is independent of
that internal key. Production identity comes from authenticated request
headers/claims, not a body-supplied owner.
