# MVP scope and limitations

## Included

- Tenant/user/trip/item/dependency persistence with explicit IDs.
- Deterministic dependency impact analysis.
- Reviewable proposed actions and human approval interrupt/resume.
- Idempotent simulated execution, canonical verification, and audit records.
- Console, LoopMessage, and Resend channel seams with webhook idempotency.
- Fake/local providers, optional evidence-bound reservation extraction, and a
  separate monitor worker.
- Chicago disruption demo and eight structural eval scenarios.

## Deliberately deferred

- Real flight/rental/hotel booking or cancellation, payment, provider writeback,
  and a claim that a paid action succeeded.
- A production queue for webhook fan-out, high-volume scheduling, or distributed
  worker leasing.
- Supabase/cloud object storage, vector retrieval, social features, rankings,
  chat, booking integrations, and a separate web product.
- Fully autonomous model-driven itinerary changes. Model output remains typed,
  evidence-bound, and behind the same policy/approval boundary.

The in-memory demo/eval mode proves graph behavior only. PostgreSQL mode is the
required evidence for durable application records and checkpoints. Real
provider credentials, production authentication, multi-process concurrency,
and deployment behavior remain environment-specific gates.
