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
- Private, undated vision boards with owner-scoped saved ideas. WhatsApp accepts
  explicit create/add/show commands and stores Instagram Reel links without
  scraping, downloads, or an Instagram API call. HTTPS links can render the
  native WhatsApp preview when the provider supplies one.
- Vision-board language can be conversational: clear save/collect/keep phrases
  infer a destination board, while a vague planning ask asks whether the user
  already has bookings or wants future inspiration.

## Deliberately deferred

- Real flight/rental/hotel booking or cancellation, payment, provider writeback,
  and a claim that a paid action succeeded.
- A production queue for webhook fan-out, high-volume scheduling, or distributed
  worker leasing.
- Supabase/cloud object storage, vector retrieval, social features, rankings,
  chat, booking integrations, and a separate web product.
- Fully autonomous model-driven itinerary changes. Model output remains typed,
  evidence-bound, and behind the same policy/approval boundary.
- Full Instagram account/Reels synchronization and remote-image collage cards.
  Account permissions and a deliberate public, expiring asset boundary are
  still required for those features; the MVP keeps the original link and
  renders private cards from saved board facts. Captioned inspiration images
  use the existing private attachment boundary and a bounded structured vision
  pass; reservation extraction output is not reused as board facts.

The in-memory demo/eval mode proves graph behavior only. PostgreSQL mode is the
required evidence for durable application records and checkpoints. Real
provider credentials, production authentication, multi-process concurrency,
and deployment behavior remain environment-specific gates.
