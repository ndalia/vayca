from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.schema import CreateTable

from vayca_agent.db.checkpoints import checkpoint_dsn
from vayca_agent.db.models import Base
from vayca_agent.db.session import normalize_database_url


def test_application_metadata_contains_required_tables_and_no_checkpoints() -> None:
    required = {
        "tenants",
        "users",
        "channel_identities",
        "conversations",
        "conversation_participants",
        "messages",
        "trips",
        "trip_members",
        "trip_travelers",
        "trip_items",
        "trip_item_travelers",
        "trip_dependencies",
        "preferences",
        "travel_policies",
        "webhook_events",
        "external_events",
        "proposed_actions",
        "approvals",
        "execution_records",
        "audit_logs",
        "monitoring_subscriptions",
        "monitoring_observations",
        "agent_runs",
        "agent_steps",
        "model_calls",
        "user_feedback",
        "recommendation_requests",
        "recommendation_candidates",
        "recommendation_features",
        "recommendation_events",
        "places",
        "place_external_identities",
        "place_evidence",
        "place_scores",
        "vision_boards",
        "vision_board_items",
        "agent_evaluations",
        "improvement_candidates",
        "agent_failures",
    }
    assert required <= set(Base.metadata.tables)
    assert not any(name.startswith("checkpoint") for name in Base.metadata.tables)


def test_idempotency_constraints_are_tenant_scoped() -> None:
    assert {
        "tenant_id",
        "source_provider",
        "external_event_id",
    } <= {
        column.name
        for constraint in Base.metadata.tables["external_events"].constraints
        if constraint.name == "uq_external_events_provider_id"
        for column in constraint.columns
    }
    assert {
        "tenant_id",
        "provider",
        "webhook_id",
    } <= {
        column.name
        for constraint in Base.metadata.tables["webhook_events"].constraints
        if constraint.name == "uq_webhook_events_delivery"
        for column in constraint.columns
    }
    assert {
        "tenant_id",
        "idempotency_key",
    } <= {
        column.name
        for constraint in Base.metadata.tables["execution_records"].constraints
        if constraint.name == "uq_execution_records_idempotency"
        for column in constraint.columns
    }


def test_resume_and_action_fields_are_persisted_with_safe_defaults() -> None:
    approval = Base.metadata.tables["approvals"]
    action = Base.metadata.tables["proposed_actions"]
    trip = Base.metadata.tables["trips"]
    assert approval.c.graph_thread_id.nullable is False
    assert approval.c.graph_thread_id.type.length == 300
    assert action.c.triggering_event_id.nullable is True
    assert action.c.estimated_cost.nullable is True
    assert action.c.estimated_cost.type.precision == 12
    assert action.c.estimated_cost.type.scale == 2
    assert action.c.currency.nullable is True
    assert action.c.currency.type.length == 3
    assert action.c.reversible.nullable is False
    assert action.c.status.nullable is False
    assert trip.c.destination.nullable is True
    assert any(
        constraint.name == "fk_proposed_actions_event_tenant"
        for constraint in action.foreign_key_constraints
    )


def test_postgres_schema_uses_jsonb_and_checkpoint_dsn_is_plain_postgres() -> None:
    sql = str(CreateTable(Base.metadata.tables["external_events"]).compile(dialect=dialect()))
    assert "JSONB" in sql
    assert (
        checkpoint_dsn("postgresql+psycopg://u:p@localhost/db") == "postgresql://u:p@localhost/db"
    )


def test_experience_store_preserves_tenant_scoped_trace_relationships() -> None:
    runs = Base.metadata.tables["agent_runs"]
    steps = Base.metadata.tables["agent_steps"]
    calls = Base.metadata.tables["model_calls"]
    feedback = Base.metadata.tables["user_feedback"]
    assert runs.c.training_eligible.default.arg is False
    assert calls.c.estimated_cost.type.scale == 8
    assert any(constraint.name == "uq_agent_steps_tenant_id_id" for constraint in steps.constraints)
    assert any(
        constraint.name == "fk_model_calls_run_tenant"
        for constraint in calls.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_user_feedback_run_tenant"
        for constraint in feedback.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_user_feedback_step_tenant"
        for constraint in feedback.foreign_key_constraints
    )


def test_recommendation_provenance_is_tenant_scoped_and_explainable() -> None:
    requests = Base.metadata.tables["recommendation_requests"]
    candidates = Base.metadata.tables["recommendation_candidates"]
    features = Base.metadata.tables["recommendation_features"]
    events = Base.metadata.tables["recommendation_events"]
    assert requests.c.pack_version.nullable is False
    assert candidates.c.passed_filters.nullable is False
    assert features.c.normalized_value.type.scale == 6
    assert any(
        constraint.name == "fk_recommendation_candidates_request_tenant"
        for constraint in candidates.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_recommendation_features_candidate_tenant"
        for constraint in features.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_recommendation_events_request_tenant"
        for constraint in events.foreign_key_constraints
    )


def test_recommendation_candidates_link_to_canonical_places() -> None:
    candidates = Base.metadata.tables["recommendation_candidates"]
    places = Base.metadata.tables["places"]
    identities = Base.metadata.tables["place_external_identities"]
    evidence = Base.metadata.tables["place_evidence"]
    scores = Base.metadata.tables["place_scores"]
    assert candidates.c.canonical_place_id.nullable is True
    assert any(
        constraint.name == "fk_recommendation_candidates_place_tenant"
        for constraint in candidates.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_place_external_identity_place_tenant"
        for constraint in identities.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_place_evidence_place_tenant"
        for constraint in evidence.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_place_score_place_tenant"
        for constraint in scores.foreign_key_constraints
    )
    assert places.c.normalized_name.nullable is False
    assert scores.c.policy_version.nullable is False


def test_vision_boards_are_owner_scoped_and_undated() -> None:
    boards = Base.metadata.tables["vision_boards"]
    items = Base.metadata.tables["vision_board_items"]
    assert {"tenant_id", "owner_user_id", "normalized_name"} <= {
        column.name
        for constraint in boards.constraints
        if constraint.name == "uq_vision_boards_owner_name"
        for column in constraint.columns
    }
    assert any(
        constraint.name == "fk_vision_boards_owner_tenant"
        for constraint in boards.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_vision_board_items_board_tenant"
        for constraint in items.foreign_key_constraints
    )
    assert {"tenant_id", "board_id", "source_url"} <= {
        column.name
        for constraint in items.constraints
        if constraint.name == "uq_vision_board_items_source"
        for column in constraint.columns
    }
    columns = {column.name for column in boards.columns} | {column.name for column in items.columns}
    assert not {"starts_on", "ends_on", "starts_at", "ends_at"} & columns


def test_agent_lab_records_are_tenant_scoped_and_reviewable() -> None:
    evaluations = Base.metadata.tables["agent_evaluations"]
    candidates = Base.metadata.tables["improvement_candidates"]
    assert evaluations.c.report_json.nullable is False
    assert evaluations.c.provenance.nullable is False
    assert any(
        constraint.name == "fk_agent_evaluations_creator_tenant"
        for constraint in evaluations.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_improvement_candidates_creator_tenant"
        for constraint in candidates.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_improvement_candidates_approver_tenant"
        for constraint in candidates.foreign_key_constraints
    )


def test_agent_failures_are_redacted_and_correlated() -> None:
    failures = Base.metadata.tables["agent_failures"]
    assert failures.c.redaction_status.default.arg == "redacted"
    assert failures.c.safe_context.nullable is False
    assert failures.c.fingerprint.type.length == 64
    assert any(
        constraint.name == "fk_agent_failures_run_tenant"
        for constraint in failures.foreign_key_constraints
    )
    assert any(
        constraint.name == "fk_agent_failures_recommendation_request_tenant"
        for constraint in failures.foreign_key_constraints
    )


def test_database_url_normalization_accepts_standard_urls() -> None:
    assert normalize_database_url("postgres://u:p@localhost/db").startswith("postgresql+psycopg://")
    assert normalize_database_url("postgresql://u:p@localhost/db").startswith(
        "postgresql+psycopg://"
    )
