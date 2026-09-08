# Local WhatsApp rollout — 2026-09-07

## Temporary DNS outage and recovery — 2026-09-08 UTC

The first replacement quick-tunnel hostname later returned public DNS NXDOMAIN
even though the local API was healthy and cloudflared reported an active connection.
An active tunnel process alone is therefore not proof of public reachability.

Replaced that failed tunnel, restarted the API/message worker with the new itinerary
origin, and updated the verified WABA callback. Public DNS, the webhook challenge,
HMAC-signed empty event, Meta callback read-back, editor HTTP 200 and fresh
inbox/delivery heartbeats passed. Private routes remained blocked. No recipient
message was sent by the operator; a real WhatsApp reply remains user-test dependent.

This is temporary recovery, not a durable-hosting fix. The user has no Cloudflare
domain and no local Cloudflare/ngrok credentials were found. A stable tunnel needs
an account-provided hostname (for example ngrok's assigned free development domain)
or a managed custom domain. Switching providers requires user approval; the local
Mac must still remain awake. Do not describe this quick tunnel as permanent hosting.

## Original rollout

The user approved backing up local trip data/media, applying migrations 0003–0009,
and restarting the API and message workers behind the existing restricted proxy.
This is a local Mac rollout, not a cloud deployment.

## Completed

- Stopped the old API and verified no other clients remained connected to the
  configured local VAYCA database before backup.
- Created a private native Postgres custom archive and media archive under ignored
  `var/backups/`. FileVault was on. The database archive listing validated and all
  25 media files matched their source hashes. No live restore was performed.
- Applied application migrations through `0009_worker_heartbeats` from
  `0002_trip_travelers`. No accounts were relinked or old messages replayed.
- Started source revision `1285fde` with the API bound to loopback and the combined
  inbox/reply worker scoped to the configured WhatsApp tenant. Both message-worker
  heartbeats were fresh. The inbox and outbox were empty before startup.
- Replaced the disconnected temporary Cloudflare tunnel while retaining the
  restricted loopback proxy. Updated API/worker itinerary origins to its new
  hostname, then updated the verified Meta WABA callback. Meta accepted the update
  and callback read-back matched.
- Verified the public challenge and an HMAC-signed empty event (HTTP 200).
  Public `/docs`, `/health` and `/v1/trips` remained blocked (HTTP 404).

## Limits and next check

- A real user WhatsApp message and reply are still unverified after this cutover.
  No test message was sent to a recipient by the operator.
- Database and storage readiness pass. Overall `/ready` remains HTTP 503 because
  five existing active flight subscriptions have no running monitor worker.
  Recurring provider polling was not enabled during this webhook update.
- Previous itinerary links use an expired tunnel hostname; request a fresh link.
  The laptop, API, message worker, proxy and temporary tunnel must remain running.
- The historical source-verification documents describe pre-rollout gates; this
  record supersedes their migration-not-applied status only for this local database.
  Cloud deployment, production readiness and restore validation remain open.
