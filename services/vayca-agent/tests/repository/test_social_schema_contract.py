import pytest
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.schema import CreateTable

from vayca_agent.api.public_routes import allowed
from vayca_agent.db.models import Base
from vayca_agent.services.capabilities import SOCIAL_CAPABILITIES
from vayca_agent.services.social import _binding_hash, _permissions, _token_hash


def test_social_foundation_is_tenant_scoped_and_extensible() -> None:
    required = {
        "graph_entity_types",
        "graph_entities",
        "graph_relationship_types",
        "graph_dimensions",
        "graph_relationships",
        "people",
        "user_person_links",
        "trip_people",
        "share_grants",
        "invitations",
        "trip_access",
        "trip_lineage",
        "trip_saves",
        "friend_requests",
        "signal_types",
        "signals",
        "domain_events",
    }
    assert required <= set(Base.metadata.tables)
    relationship = Base.metadata.tables["graph_relationships"]
    assert relationship.c.dedupe_key.nullable is False
    assert any(
        constraint.name == "uq_graph_relationships_dedupe"
        for constraint in relationship.constraints
    )
    assert "skiing" not in {column.name for column in relationship.columns}
    assert "property_schema" in Base.metadata.tables["graph_entity_types"].c
    events = Base.metadata.tables["domain_events"]
    assert events.c.idempotency_key.nullable is True
    assert any(
        constraint.name == "uq_domain_events_idempotency" for constraint in events.constraints
    )


def test_social_tables_compile_for_postgres() -> None:
    for name in (
        "graph_relationships",
        "people",
        "share_grants",
        "trip_access",
        "signals",
        "domain_events",
    ):
        sql = str(CreateTable(Base.metadata.tables[name]).compile(dialect=dialect()))
        assert "CREATE TABLE" in sql


def test_share_tokens_are_hashed_and_permissions_are_bounded() -> None:
    raw = "opaque-token-123"
    assert _token_hash(raw) != raw
    assert len(_token_hash(raw)) == 64
    assert _binding_hash("+15555550123") == _binding_hash("+15555550123")
    assert _binding_hash("+15555550123") != "+15555550123"
    assert "token" not in {column.name for column in Base.metadata.tables["share_grants"].columns}
    with pytest.raises(ValueError, match="unknown"):
        _permissions({"delete": True})
    with pytest.raises(ValueError, match="view"):
        _permissions({"view": False})
    permissions = _permissions({"manage": True})
    assert permissions["view"] is True and permissions["edit"] is True


def test_share_preview_is_public_but_claim_and_social_mutations_are_private() -> None:
    token = "a" * 43
    assert allowed("GET", "/") is True
    assert allowed("GET", "/styles.css") is True
    assert allowed("GET", "/assets/hero-train.jpg") is True
    assert allowed("GET", "/assets/vayca-logo.png") is True
    assert allowed("GET", "/assets/vayca-icon.png") is True
    assert allowed("POST", "/assets/hero-train.jpg") is False
    assert allowed("GET", f"/v1/shares/{token}") is True
    assert allowed("POST", f"/v1/shares/{token}/claim") is False
    assert allowed("POST", "/v1/people") is False
    assert allowed("GET", "/v1/trips/00000000-0000-0000-0000-000000000001") is False


def test_social_capabilities_have_typed_inputs_and_risk_metadata() -> None:
    described = SOCIAL_CAPABILITIES.describe()
    keys = {item["key"] for item in described}
    assert {"share_trip", "claim_trip_share", "save_trip", "copy_trip", "join_trip"} <= keys
    assert all(item["version"] == "v1" for item in described)
    assert SOCIAL_CAPABILITIES.get("copy_trip").input_model.__name__ == "TripCopyRequest"
