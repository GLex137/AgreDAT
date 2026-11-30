"""Only disposable test databases: empty downgrade/upgrade and SQL generation."""

from io import StringIO

from alembic import command
from alembic.config import Config


def test_empty_schema_roundtrip(settings):
    config = Config("alembic.ini")
    command.downgrade(config, "base")
    command.upgrade(config, "head")


def test_postgres_ddl_contains_head_integrity(monkeypatch):
    monkeypatch.delenv("AGREDAT_DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/agredat_test")
    output = StringIO()
    config = Config("alembic.ini", output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert "DEFERRABLE INITIALLY DEFERRED" in sql
    assert "uq_material_request" in sql
    assert "fk_material_head" in sql
