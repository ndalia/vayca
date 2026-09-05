# Architecture

## Decisions

- One FastAPI service, one separate async monitor process, one PostgreSQL database.
- PostgreSQL application tables are canonical. LangGraph checkpoints are resumable workflow state and contain IDs, not copied trip objects.
- SQLAlchemy 2 async uses psycopg 3. Alembic owns application tables; `AsyncPostgresSaver.setup()` owns checkpoint tables.
- A compiled `StateGraph` performs explicit routing, deterministic impact analysis and policy checks, `interrupt()` for approval, simulated idempotent execution, verification, persistence, and response.
- External systems sit behind small protocols. Console and fake providers make the full demo credential-free.
- `ModelFactory` wraps LangChain `init_chat_model`; the deterministic fake disruption path does not require a model call.
- Every business record is tenant-scoped. Repositories accept tenant identity instead of trusting an owner from inbound payloads.

## Runtime flow

```mermaid
flowchart LR
  C[LoopMessage / Resend / local] --> N[normalize envelope]
  N --> A[application entry]
  E[provider event] --> A
  A --> G[LangGraph]
  G --> S[domain services]
  S --> P[(PostgreSQL canonical state)]
  G --> K[(PostgreSQL checkpoints)]
  G --> O[outbound message]
  O --> C
```

## Disruption graph

`load_context -> classify -> disruption -> propose_actions -> policy -> approval interrupt -> execute -> verify -> persist -> respond`

Obvious entrypoints route deterministically. The approval node creates no external side effect. Execution follows approval and uses a database-unique idempotency key. Rejection skips execution and records a concise response.

## Security and limits

- Provider keys stay in environment variables; logs carry IDs, transitions, durations, and optional usage—not documents, secrets, or confirmation references.
- LoopMessage webhook authorization uses a configured header token; its documented `webhook_id` is the delivery idempotency key.
- Resend uses Svix headers and a configured webhook secret; `svix-id` is the delivery idempotency key.
- V1 never books, cancels, charges, or claims a paid action succeeded. The executor is simulated.
- No Temporal, Redis, Kafka, vector database, Kubernetes, Terraform, social UI, or new web product.

