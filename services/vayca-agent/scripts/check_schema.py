"""Read-only deployment gate: schema changes require a separately approved migration."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from vayca_agent.config import get_settings
from vayca_agent.db.session import create_engine
from vayca_agent.logging import run_process


async def run():
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    engine = create_engine(get_settings().database_url)
    try:
        async with engine.connect() as connection:
            current = (
                await connection.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one()
            if current != head:
                raise RuntimeError("Database migration approval required before deployment")
            for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                exists = await connection.scalar(
                    text("SELECT to_regclass(:table)"), {"table": table}
                )
                if not exists:
                    raise RuntimeError("Checkpoint schema setup required before deployment")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    run_process(run())
