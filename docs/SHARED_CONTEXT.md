# Shared context beneath VAYCA

## Scope and repository mapping

VAYCA remains a travel product. The canonical traveler runtime is the Python
service in `services/vayca-agent`; the native photo-discovery preview is not a
second context authority.

| Need                         | Existing implementation to reuse                                                                                    |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Account and human identity   | `User`, `Person`, `UserPersonLink` in `db/models.py`; `ensure_user_person` in `services/social.py`                  |
| Trips and itinerary          | `Trip`, `TripItem`, `TripMember`; `services/plans.py`, versioned drafts and text reorder                            |
| Private memory               | `Preference`; explicit source-bound writes in `services/user_memory.py`                                             |
| Relationships and provenance | `GraphRelationship`, `Signal`, recommendation request/candidate/event records                                       |
| Sharing and invitations      | `ShareGrant`, `Invitation`, `TripAccess`, recipient-bound sessions in `services/social.py`                          |
| Authorization                | Existing authenticated tenant/user scope and `trip_access`; membership never substitutes for authenticated identity |
| Changes and outcomes         | `ProposedAction`, approval/execution records, audited itinerary revisions, `DomainEvent`                            |
| Evaluation                   | Provider-independent pytest cases plus the existing traveler replay harness                                         |

## Incremental implementation plan

1. Add a trip-owned private SharedSpace, active owner membership referencing the
   existing Person, typed context facts and simple use/disclosure grants. Use
   tenant-composite foreign keys and the existing SQLAlchemy unit of work.
2. Add a pure `domain/context.py` compiler and deterministic group resolver.
   Compile only relevant, permitted facts; retain individual strengths and
   provenance; report conflicting strong preferences instead of averaging them.
3. Connect the existing recommendation and trip-style paths through the compiler.
   Project recognized legacy preferences without copying their authority into a
   second store. Do not retrieve arbitrary free-text memories as preferences.
4. Verify solo creation, recommendation hard constraints, tenant isolation and
   synthetic group privacy before expanding invitation or UI behavior.

The first slice does not introduce group UI, voting, agent adapters, another
relationship store, another invitation mechanism, or a new plan mutation engine.
Existing approvals remain required where they are required today.

## Interfaces and privacy

`CompileContextRequest` identifies tenant, authenticated actor's Person, space,
task, and optional active participants. `CompiledContext` separates hard
constraints, soft preferences, social signals, conflicts, missing signals,
provenance and disclosure metadata. Core types do not import travel services,
SQLAlchemy, model providers, or transport adapters.

Tasks select an explicit fact registry: dining does not retrieve flight-seat
preferences. Dietary restrictions are hard constraints. Dollar budgets keep
their currency and amount; they are not silently translated to provider price
levels. Unsupported evidence must remain unverified, not be called feasible.

Private context is available only to its owner in a truly solo space. Selecting
a one-person subset of a shared space does not declassify private facts. A
use-only grant is not disclosure permission. To influence shared reasoning
without exposing a private explanation, the owner must publish a separate
validated derived constraint. For example, publish an allowed USD 50 dinner
budget, not the private financial explanation or its source text.

## Migration and rollout

Use the next Alembic migration after `0025_evaluation_budget`. Existing trips
receive their own private space and owner membership; no private preference is
automatically shared. New trip creation must establish the same invariant in one
transaction. Reuse stable existing Person links. Apply migrations explicitly
through the existing deployment migration path, never on a normal read.

Review migration behavior against a disposable database and a backfilled trip
before hosted rollout. The normal relational records remain authoritative;
events are history and outcome evidence, not event sourcing.

Existing `TripMember` and `TripAccess` records remain authoritative for the live
audience; compilation must account for claims and revocations without turning
stored context membership into a second access-control system. Itinerary-only
view permission does not itself authorize context compilation. New fact and
grant writes also check current trip edit permission.

## Verification

From `services/vayca-agent`, run the provider-free compiler scenarios:

```sh
.venv-ci/bin/pytest tests/evals/test_context_compiler.py -q
```

The synthetic checks cover vegetarian preservation, private financial context
versus a derived budget, incompatible strong activity preferences, trusted
recommendation provenance, irrelevant flight memory, removed memberships,
tenant-mismatched grants and malformed structured payloads. Small fixture
metrics are acceptance checks, not statistical claims about production quality.

Before committing, run the full repository gate with the dedicated local
`TEST_DATABASE_URL` pointing to disposable `vayca_test`:

```sh
sh tools/check-ci.sh all
```

After the solo slice, the next acceptance journey is the existing secure invite
claim leading to a second active membership, explicit participant consent and
two-person compilation. Reuse the current proposal/revision service for group
changes; do not enable invisible model mutations or auto-approve group changes.
