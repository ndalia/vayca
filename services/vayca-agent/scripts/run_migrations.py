"""Approved deployment entrypoint; upgrade to head with payload-free failure output."""

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config

from vayca_agent.config import get_settings, validate_runtime_settings
from vayca_agent.logging import get_logger, log_request, run_process


async def run():
    settings = get_settings()
    validate_runtime_settings(settings)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    log_request(get_logger(), "migration_started")
    await asyncio.to_thread(command.upgrade, config, "head")
    log_request(get_logger(), "migration_completed")


if __name__ == "__main__":
    run_process(run())
