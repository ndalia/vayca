# Local WhatsApp rollout — 2026-09-07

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
