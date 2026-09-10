# VAYCA admin cost view

The hosted agent can expose a private `/admin` page when both `ADMIN_USERNAME` and
`ADMIN_PASSWORD` are configured in the service environment. It uses HTTP Basic Auth, so keep
the service behind HTTPS and store the password in Secret Manager. Do not reuse the internal API
gateway key in a browser.

The Cloud Run deployment maps `vayca-admin-username` and `vayca-admin-password` Secret Manager
entries to those environment variables. The marketing site's `/admin` link redirects to the same
Cloud Run page.

The first slice is intentionally read-only and reuses durable records already in Postgres:

- model-call token estimates from `model_calls`, linked to `agent_runs` and `agent_steps`;
- recommendation provider estimates from `recommendation_requests`;
- breakdowns by provider, task/iteration, tool, user, run, and recent event.

Local configuration uses `ADMIN_USERNAME` and `ADMIN_PASSWORD`; provision the matching Cloud Run
secrets before deploying so `/admin` is available there.

These are application estimates, not account invoices. OpenAI account-level credits/retries,
Google Cloud Billing, Cloud Run, Cloud SQL, GCS, build/storage charges, and unrecorded Google API
calls are shown as uncovered in the UI. Adding those sources needs a separately authorized
durable cost-ledger/import migration and provider billing credentials; this change does not
create or apply that migration.

For local testing, set `ADMIN_USERNAME=ops` and `ADMIN_PASSWORD=...` in the ignored environment,
start the agent, and open `http://127.0.0.1:8000/admin`. The browser will prompt for the Basic Auth
credentials.
