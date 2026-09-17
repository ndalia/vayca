# Current VAYCA agent architecture

Inspected against `origin/master` commit `dc0eedb` before this change. The canonical
traveler itinerary is in `services/vayca-agent` (Python/FastAPI/SQLAlchemy). Expo in
`apps/mobile` is a separate discovery surface; Fastify and the TypeScript worker
are bounded demo/reconstruction paths. This work does not replace those surfaces.

## Flow A: generate a trip

1. `services/runtime.py:_trip_query_reply` starts an AgentRun; `_answer_trip_query`
   routes normalized `/v1/messages` and webhook input. WhatsApp intake/coordinator resolves the authenticated tenant/user and current
   conversation/trip. `services/plan_conversation.py:plan_reply` handles planning
   conversation state and explicit trip creation. `services/recommendations.py:recommend`
   assembles an authorized `plans.agenda`, user preferences, and
   `shared_context.compile_trip_context` facts, constraints, and contextual preferences.
2. Recommendation domain packs supply instruction components. Depending on the
   configured backend, generation uses the normalized Places engine or model/web
   research. `services/modeling.py:ModelRouter` selects a model tier, calls the
   configured provider, normalizes usage/results, and records observer events.
   It is not the authority for authorizing itinerary writes.
3. Existing Places adapters, recommendation geography/hours checks and
   `services/sightseeing.py:build_day_draft` construct sourced feasible stops.
   The deterministic scheduler handles occupied windows and travel estimates;
   missing hours/routes remain explicitly uncertain.
4. `services/itinerary_drafts.py` freezes versioned, sourced drafts in conversation
   metadata. Accepted plans go through `services/plans.py:save_plan` into SQLAlchemy
   `TripItem` rows. The itinerary API and `agenda_text`/the existing itinerary editor
   render the stored view. A recommendation is not automatically an accepted plan.

## Flow B: a traveler changes context

1. `plan_conversation._replan_proposal_reply` and `api/itinerary.py` call the same
   `services/itinerary_replanning.py:create_replan_proposal` path with an authorized
   agenda and conversation. Agent Lab also exercises this production function.
2. Before this change, `parse_replan_request` recognized a bounded set of fatigue,
   walking, spend, timing, and preservation requests. This path was deterministic;
   it did **not** call an LLM to reason over the itinerary.
3. `_affected_items` protected past, booked, flight and explicitly preserved items,
   but selected almost every remaining editable future item in the target window.
   `_preferences`, `_candidate_options`, and `_build_option` reused frozen sourced
   options with `build_day_draft` to construct alternative proposals. This broad
   selection was the central source of avoidable itinerary destruction.
4. Proposals are short-lived and bound to the input revision. Explicit acceptance
   uses `apply_replan`, checks ownership/revision/commitments, and calls `save_plan`.
   Proposal generation does not mutate `TripItem` rows. Existing undo/idempotency
   and sharing authorization remain authoritative.

The LangGraph disruption-event flow (`graph/builder.py`) is separate: load context,
classify, propose actions, enforce policy, approve/execute, verify, persist and respond.
It does not replace the consumer proposal/apply path above. Generic free-form edits
also have a bounded structured `Proposal` model in `plan_conversation.py`; explicit
replan requests route through the deterministic service first.

## Existing shared seams

- `domain/context.py`, `services/shared_context.py`, conversation metadata and
  recommendation `SightseeingPreferences` already carry user/trip context.
- `domain/providers.py` and `providers/base.py` already define normalized weather,
  flight, map, search and storage contracts. `recommendation/models.py` and
  `recommendation/providers.py` define Places and route-related contracts.
- Weather implementations include Open-Meteo and WeatherAPI; flight implementations
  include AirLabs, AeroDataBox and FlightAware. Fake providers are explicit fixtures.
  Google/Overture-related Places implementations are selected by configuration.
- The official MCP Python SDK was already a dependency. `lab/environment.py` and
  `lab/client.py` implement a real, isolated stdio MCP test environment. That fixture
  environment is not a production travel provider.
- `services/experience.py:ExperienceStore` persists scoped `AgentRun`, `AgentStep`,
  `ModelCall`, feedback, tokens and estimated costs. Training defaults to excluded;
  existing exports require explicit consent and redaction. Lab `TraceRecorder`
  records observable actions, not hidden reasoning.
- Existing `evals/` includes traveler mock/live harnesses, golden and holdout cases,
  recommendation metrics, failure fixtures, and promotion checks. Existing tests
  cover API authorization, persistence, recommendation feasibility and replanning.

## Integration constraints for this change

Keep the canonical deterministic proposal/apply pipeline. Add scoped preference
and decision dependencies at its affected-item boundary; preserve compatible
inputs and authorized write semantics. Wrap existing providers with local canonical
operations and an optional official MCP registration surface. Add bounded trace
metadata around existing execution/model/tool seams and retain ExperienceStore.
Extend offline evals; never route optimization or an LLM judge through a live user
request. Since production replanning currently has no prompt, distinguish a tested
offline prompt-based intent experiment from a promoted production capability.
