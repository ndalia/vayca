"""The additive hosted-Lab migration preserves existing tables and stored evidence."""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect
from tests.services.test_lab_runs import factory  # noqa: F401

from vayca_agent.db.lab_accounts import LabWorkspace


async def test_lab_migration_is_additive_idempotent_and_refuses_data_loss(factory):  # noqa: F811
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0027_lab_accounts_runs.py"
    spec = importlib.util.spec_from_file_location("lab_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def verify(connection):
        before = set(inspect(connection).get_table_names())
        with Operations.context(MigrationContext.configure(connection)):
            module.downgrade()
            assert set(inspect(connection).get_table_names()) == before - {
                model.__tablename__ for model in module.TABLES
            }
            module.upgrade()
            module.upgrade()
            assert set(inspect(connection).get_table_names()) == before

    async with factory() as session:
        async with session.bind.begin() as connection:
            await connection.run_sync(verify)
        async with session.begin():
            session.add(LabWorkspace(name="Retain this workspace"))

    def refuse(connection):
        with Operations.context(MigrationContext.configure(connection)):
            with pytest.raises(RuntimeError, match="contains Lab data; refusing downgrade"):
                module.downgrade()

    async with factory() as session, session.bind.begin() as connection:
        await connection.run_sync(refuse)
