"""Add durable place facts and the required PostGIS expression index."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import PlaceFactRecord

revision = "0019_places_corpus"
down_revision = "0018_recommendation_place"
branch_labels = None
depends_on = None


def _require_postgres(bind) -> None:
    if bind.dialect.name != "postgresql":
        raise RuntimeError("migration 0019 requires PostgreSQL with PostGIS")


def upgrade() -> None:
    bind = op.get_bind()
    _require_postgres(bind)
    # Do not silently omit spatial capability.  A failed extension install
    # aborts the migration and keeps the service from advertising geo search.
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    PlaceFactRecord.__table__.create(bind, checkfirst=True)
    tables = set(inspect(bind).get_table_names())
    if "places" not in tables:
        raise RuntimeError("migration 0019 requires the places table from migration 0017")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_places_geo_gist
        ON places USING GIST (
            (ST_SetSRID(
                ST_MakePoint(
                    longitude::double precision,
                    latitude::double precision
                ),
                4326
            )::geography)
        )
        WHERE latitude IS NOT NULL AND longitude IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_places_geometry_gist
        ON places USING GIST (
            (ST_SetSRID(
                ST_MakePoint(
                    longitude::double precision,
                    latitude::double precision
                ),
                4326
            ))
        )
        WHERE latitude IS NOT NULL AND longitude IS NOT NULL
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    _require_postgres(bind)
    if (
        "place_facts" in inspect(bind).get_table_names()
        and bind.execute(text("SELECT 1 FROM place_facts LIMIT 1")).first()
    ):
        raise RuntimeError("place_facts contains place intelligence data")
    op.execute("DROP INDEX IF EXISTS ix_places_geo_gist")
    op.execute("DROP INDEX IF EXISTS ix_places_geometry_gist")
    if "place_facts" in inspect(bind).get_table_names():
        PlaceFactRecord.__table__.drop(bind)
