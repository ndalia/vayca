# Disruption graph

`build_graph(checkpointer, dependencies)` compiles the one resumable
`StateGraph`. Every callback is injected through `GraphDependencies`, so tests
can use deterministic fakes while the application runtime binds the same nodes
to tenant-scoped repositories and providers.

1. `load_context` validates IDs and loads relevant item IDs.
2. `classify` identifies a message or disruption event.
3. `disruption` runs deterministic dependency traversal and records affected
   item IDs, severity, and a bounded summary.
4. `propose_actions` persists action IDs and keeps action objects out of graph
   state.
5. `policy` allows, holds for approval, or denies before any executor call.
6. `ensure_approval` creates one idempotent approval per action.
7. `approval` interrupts with action summaries. A resume value of `YES`/approved
   continues; `NO`/rejected persists a no-effect terminal result.
8. `execute` passes a stable `execution:{request}:{action}` key to the
   simulated/provider executor.
9. `verify`, `persist`, and `respond` verify canonical updates, mark accepted
   events, write an audit entry, and send a bounded response.

The first non-read-only graph operation is after the approval interrupt. A
checkpoint can therefore be restarted between proposal and approval without
executing an action. Replaying an approved thread reuses the execution record
and its idempotency key.

## State contract

Checkpoint state includes request, tenant/user/conversation/trip/event/message
IDs, entrypoint/intent, relevant and affected item IDs, proposed/approval/action
IDs, policy and execution statuses, bounded error fields, and response text.
Canonical `Trip`, `TripItem`, `TripDependency`, `ProposedAction`, and provider
objects are loaded through callbacks rather than serialized into the graph.

`ImpactAnalysisService` traverses only explicit dependency edges. Dining that
misses its start is `impossible`; a late rental pickup is `high_risk` (shown as
“high risk”); an item with sufficient slack is `unaffected`. The Chicago demo
prints “risky” for the rental label while preserving the service's
`high_risk` wire value.

## Resume API

`POST /v1/approvals/{approval_id}/respond` accepts `{ "approved": true }` or
`{ "decision": "approved" }` (and the corresponding rejected forms). The
approval ID and authenticated tenant/user are checked before the stored graph
thread is resumed.
