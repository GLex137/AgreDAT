"""Disposable databases only; shared migration setup for API and schema verification."""

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete

from agredat.api import create_app
from agredat.config import Settings
from agredat.storage import metadata


@pytest.fixture
def settings(tmp_path, monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL", "sqlite:///" + (tmp_path / "test.db").as_posix())
    if not url.startswith("sqlite") and not url.split("?", 1)[0].endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL must point to a database ending in _test")
    monkeypatch.delenv("AGREDAT_DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config("alembic.ini"), "head")
    settings = Settings(
        database_url=url,
        admin_password="test-password-only-for-isolated-tests",
        origin="http://testserver",
    )
    app = create_app(settings)
    with app.state.store.engine.begin() as conn:
        for table in reversed(metadata.sorted_tables):
            conn.execute(delete(table))
    app.state.store.engine.dispose()
    return settings
