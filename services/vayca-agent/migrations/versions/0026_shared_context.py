"""Add private trip context spaces and backfill canonical memberships."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from alembic import op
from sqlalchemy import Column, inspect, select, text, update
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as postgres_insert

from vayca_agent.db.models import (
    ContextFactRecord,
    ContextGrantRecord,
    ContextMembership,
    GraphEntity,
    GraphEntityType,
    Person,
    SharedSpace,
    Trip,
    TripAccess,
    TripMember,
    User,
    UserPersonLink,
)

revision = "0026_shared_context"
down_revision = "0025_evaluation_budget"
branch_labels = None
depends_on = None


def _now() -> datetime:
    return datetime.now(UTC)


def _insert_once(bind, table, values, conflict_columns) -> None:
    bind.execute(
        postgres_insert(table)
        .values(**values)
        .on_conflict_do_nothing(index_elements=list(conflict_columns))
    )


def _ensure_user_person(bind, tenant_id: UUID, user_id: UUID) -> UUID:
    people = Person.__table__
    links = UserPersonLink.__table__
    linked_person_id = bind.execute(
        select(links.c.person_id)
        .where(
            links.c.tenant_id == tenant_id,
            links.c.user_id == user_id,
        )
        .order_by(links.c.created_at)
        .limit(1)
    ).scalar_one_or_none()
    if linked_person_id is not None:
        return linked_person_id
    existing = bind.execute(
        select(people.c.id).where(
            people.c.tenant_id == tenant_id,
            people.c.linked_user_id == user_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        person_id = existing
    else:
        user = bind.execute(
            select(User.__table__.c.display_name).where(
                User.__table__.c.tenant_id == tenant_id,
                User.__table__.c.id == user_id,
            )
        ).scalar_one_or_none()
        if user is None:
            raise RuntimeError("trip owner/member user is missing during shared-context backfill")
        entity_types = GraphEntityType.__table__
        entity_type_id = bind.execute(
            select(entity_types.c.id).where(
                entity_types.c.tenant_id == tenant_id,
                entity_types.c.key == "PERSON",
            )
        ).scalar_one_or_none()
        if entity_type_id is None:
            entity_type_id = uuid4()
            _insert_once(
                bind,
                entity_types,
                {
                    "id": entity_type_id,
                    "tenant_id": tenant_id,
                    "key": "PERSON",
                    "name": "Person",
                    "description": "",
                    "property_schema": {},
                    "capabilities": [],
                    "schema_version": "v1",
                    "active": True,
                },
                ("tenant_id", "key"),
            )
            entity_type_id = bind.execute(
                select(entity_types.c.id).where(
                    entity_types.c.tenant_id == tenant_id,
                    entity_types.c.key == "PERSON",
                )
            ).scalar_one()
        entities = GraphEntity.__table__
        canonical_ref = f"user:{user_id}"
        entity_id = bind.execute(
            select(entities.c.id).where(
                entities.c.tenant_id == tenant_id,
                entities.c.entity_type_id == entity_type_id,
                entities.c.canonical_ref == canonical_ref,
            )
        ).scalar_one_or_none()
        if entity_id is None:
            entity_id = uuid4()
            _insert_once(
                bind,
                entities,
                {
                    "id": entity_id,
                    "tenant_id": tenant_id,
                    "entity_type_id": entity_type_id,
                    "canonical_ref": canonical_ref,
                    "display_name": str(user)[:300],
                    "properties": {},
                    "schema_version": "v1",
                },
                ("tenant_id", "entity_type_id", "canonical_ref"),
            )
            entity_id = bind.execute(
                select(entities.c.id).where(
                    entities.c.tenant_id == tenant_id,
                    entities.c.entity_type_id == entity_type_id,
                    entities.c.canonical_ref == canonical_ref,
                )
            ).scalar_one()
        person_id = uuid5(NAMESPACE_URL, f"vayca:person:{tenant_id}:{user_id}")
        _insert_once(
            bind,
            people,
            {
                "id": person_id,
                "tenant_id": tenant_id,
                "graph_entity_id": entity_id,
                "display_name": str(user)[:200],
                "linked_user_id": user_id,
                "created_by_user_id": user_id,
                "status": "claimed",
                "metadata": {},
            },
            ("tenant_id", "graph_entity_id"),
        )
        person_id = bind.execute(
            select(people.c.id).where(
                people.c.tenant_id == tenant_id,
                people.c.graph_entity_id == entity_id,
            )
        ).scalar_one()
    _insert_once(
        bind,
        links,
        {
            "id": uuid5(NAMESPACE_URL, f"vayca:user-person:{tenant_id}:{user_id}"),
            "tenant_id": tenant_id,
            "user_id": user_id,
            "person_id": person_id,
            "link_type": "account",
            "verified_at": _now(),
        },
        ("tenant_id", "user_id", "person_id"),
    )
    return person_id


def _upsert_membership(bind, tenant_id, space_id, person_id, role, status) -> None:
    table = ContextMembership.__table__
    now = _now()
    bind.execute(
        postgres_insert(table)
        .values(
            id=uuid4(),
            tenant_id=tenant_id,
            space_id=space_id,
            person_id=person_id,
            role=role,
            status=status,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["tenant_id", "space_id", "person_id"],
            set_={"role": role, "status": status, "updated_at": now},
        )
    )


def _backfill_trip(bind, trip_row) -> None:
    tenant_id = trip_row.tenant_id
    trip_id = trip_row.id
    space_id = trip_row.shared_space_id or uuid5(
        NAMESPACE_URL, f"vayca:shared-space:{tenant_id}:{trip_id}"
    )
    _insert_once(
        bind,
        SharedSpace.__table__,
        {
            "id": space_id,
            "tenant_id": tenant_id,
            "type": "trip",
            "visibility": "private",
        },
        ("tenant_id", "id"),
    )
    bind.execute(
        update(Trip.__table__)
        .where(
            Trip.__table__.c.tenant_id == tenant_id,
            Trip.__table__.c.id == trip_id,
            Trip.__table__.c.shared_space_id.is_(None),
        )
        .values(shared_space_id=space_id)
    )

    owner_person_id = _ensure_user_person(bind, tenant_id, trip_row.owner_user_id)

    grants = text(
        "SELECT i.person_id, i.status AS invitation_status, "
        "sg.permission_set FROM invitations i "
        "JOIN share_grants sg ON sg.tenant_id = i.tenant_id "
        "AND sg.id = i.share_grant_id "
        "WHERE i.tenant_id = :tenant_id AND sg.trip_id = :trip_id "
        "AND i.person_id IS NOT NULL"
    )
    for row in bind.execute(grants, {"tenant_id": tenant_id, "trip_id": trip_id}).mappings():
        status = (
            "invited"
            if row["invitation_status"] in {"pending", "opened"}
            else "removed"
            if row["invitation_status"] in {"revoked", "expired"}
            else None
        )
        if status is not None:
            permissions = row["permission_set"] or {}
            role = "member" if permissions.get("edit") else "viewer"
            _upsert_membership(bind, tenant_id, space_id, row["person_id"], role, status)

    for row in bind.execute(
        select(TripAccess.__table__).where(
            TripAccess.__table__.c.tenant_id == tenant_id,
            TripAccess.__table__.c.trip_id == trip_id,
        )
    ).mappings():
        person_id = _ensure_user_person(bind, tenant_id, row.user_id)
        permissions = row.permission_set or {}
        status = "active" if row.revoked_at is None and permissions.get("view") else "removed"
        role = "member" if permissions.get("edit") else "viewer"
        _upsert_membership(bind, tenant_id, space_id, person_id, role, status)

    for row in bind.execute(
        select(TripMember.__table__).where(
            TripMember.__table__.c.tenant_id == tenant_id,
            TripMember.__table__.c.trip_id == trip_id,
        )
    ).mappings():
        person_id = _ensure_user_person(bind, tenant_id, row.user_id)
        _upsert_membership(bind, tenant_id, space_id, person_id, "member", "active")

    # Owner authority wins over any stale invitation/member projection.
    _upsert_membership(bind, tenant_id, space_id, owner_person_id, "owner", "active")


def upgrade() -> None:
    bind = op.get_bind()
    SharedSpace.__table__.create(bind, checkfirst=True)
    ContextMembership.__table__.create(bind, checkfirst=True)
    ContextFactRecord.__table__.create(bind, checkfirst=True)
    ContextGrantRecord.__table__.create(bind, checkfirst=True)

    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("trips")}
    if "shared_space_id" not in columns:
        op.add_column(
            "trips",
            Column("shared_space_id", PGUUID(as_uuid=True), nullable=True),
        )
    inspector = inspect(bind)
    unique_names = {item["name"] for item in inspector.get_unique_constraints("trips")}
    if "uq_trips_shared_space" not in unique_names:
        op.create_unique_constraint(
            "uq_trips_shared_space", "trips", ["tenant_id", "shared_space_id"]
        )
    foreign_names = {item["name"] for item in inspector.get_foreign_keys("trips")}
    if "fk_trips_shared_space_tenant" not in foreign_names:
        op.create_foreign_key(
            "fk_trips_shared_space_tenant",
            "trips",
            "shared_spaces",
            ["tenant_id", "shared_space_id"],
            ["tenant_id", "id"],
            ondelete="RESTRICT",
        )

    for trip_row in bind.execute(select(Trip.__table__)).mappings():
        _backfill_trip(bind, trip_row)
    if bind.execute(
        select(Trip.__table__.c.id).where(Trip.__table__.c.shared_space_id.is_(None)).limit(1)
    ).first():
        raise RuntimeError("shared-context backfill left a trip without a shared space")
    inspector = inspect(bind)
    trip_column = next(
        column for column in inspector.get_columns("trips") if column["name"] == "shared_space_id"
    )
    if trip_column["nullable"]:
        op.alter_column("trips", "shared_space_id", nullable=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    for model in (
        ContextGrantRecord,
        ContextFactRecord,
        ContextMembership,
        SharedSpace,
    ):
        if (
            model.__tablename__ in tables
            and bind.execute(select(model.__table__.c.id).limit(1)).first()
        ):
            raise RuntimeError(
                f"{model.__tablename__} contains shared-context data; refusing downgrade"
            )
    foreign_names = {item["name"] for item in inspector.get_foreign_keys("trips")}
    if "fk_trips_shared_space_tenant" in foreign_names:
        op.drop_constraint("fk_trips_shared_space_tenant", "trips", type_="foreignkey")
    unique_names = {item["name"] for item in inspector.get_unique_constraints("trips")}
    if "uq_trips_shared_space" in unique_names:
        op.drop_constraint("uq_trips_shared_space", "trips", type_="unique")
    columns = {column["name"] for column in inspector.get_columns("trips")}
    if "shared_space_id" in columns:
        op.drop_column("trips", "shared_space_id")
    ContextGrantRecord.__table__.drop(bind, checkfirst=True)
    ContextFactRecord.__table__.drop(bind, checkfirst=True)
    ContextMembership.__table__.drop(bind, checkfirst=True)
    SharedSpace.__table__.drop(bind, checkfirst=True)
