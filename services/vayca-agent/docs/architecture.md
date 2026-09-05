# VAYCA agent architecture

The agent is an independently deployable Python service. PostgreSQL owns
canonical tenant, identity, trip, event, approval, action, execution, and
audit records. LangGraph owns resumable control state in its checkpoint tables;
checkpoint state stores IDs and bounded scalars, not copied itinerary objects.

```mermaid
flowchart LR
  W[LoopMessage / Resend / API] --> N[normalize + authenticate]
  N --> C[ApplicationCoordinator]
  C --> G[LangGraph disruption graph]
  G --> D[Impact + policy services]
  D --> P[(PostgreSQL canonical records)]
  G --> K[(LangGraph checkpoints)]
  G --> X[simulated executor]
  G --> O[Console / configured channel]
  M[MonitorWorker] --> P
  M --> G
```

The normal graph is:

`load_context → classify → disruption → propose_actions → policy → ensure_approval → approval interrupt → execute → verify → persist → respond`.

The API maps authenticated tenant/user headers into `RequestScope`; request
bodies cannot select an owner. `ApplicationCoordinator` is the persistence
boundary used by the runtime and reuses the same graph for messages, events,
and approval resumes. `MonitorWorker` is a separate async process boundary for
due provider observations.

V1 is deliberately conservative. Fake flight/weather/search/maps providers,
local storage, a simulated action executor, and Console output make the local
path credential-free. No paid booking, cancellation, provider write, charge,
or claim that an external action succeeded is performed.

## Runtime boundaries

- Run FastAPI with `vayca_agent.main:app`.
- Run migrations with Alembic; initialize LangGraph checkpoint tables with
  `AsyncPostgresSaver.setup()` (the FastAPI lifespan does this once a runtime
  factory is supplied).
- Keep `DATABASE_URL`, provider credentials, webhook secrets, and model keys on
  the service side. Mobile clients receive neither database nor provider
  secrets.
- Production requests must provide authenticated `X-Tenant-ID` and `X-User-ID`
  (or the documented authenticated aliases). Development/test defaults are
  stable fixtures only.

There is one explicit parent graph, not a peer-to-peer agent swarm. A model is
an optional extraction/research seam; deterministic disruption analysis is the
MVP authority for impact, approval, and persistence decisions.
