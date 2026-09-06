"""CI must run the Postgres checks, not silently skip durability proof."""

import os

import pytest


def pytest_sessionstart(session):
    if os.environ.get("CI") == "true" and not os.environ.get("TEST_DATABASE_URL"):
        raise pytest.UsageError("CI requires TEST_DATABASE_URL for a disposable Postgres database")
