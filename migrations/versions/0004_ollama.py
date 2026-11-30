"""Add Ollama selection without changing existing profiles or encrypted credentials."""

from alembic import op

revision = "0004_ollama"
down_revision = "0003_provider_settings"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("provider_settings") as batch:
        batch.drop_constraint("ck_settings_provider", type_="check")
        batch.create_check_constraint(
            "ck_settings_provider", "provider IN ('openrouter', 'llama.cpp', 'ollama')"
        )


def downgrade():
    # Only supported in an empty disposable database: an Ollama row prevents downgrade.
    with op.batch_alter_table("provider_settings") as batch:
        batch.drop_constraint("ck_settings_provider", type_="check")
        batch.create_check_constraint(
            "ck_settings_provider", "provider IN ('openrouter', 'llama.cpp')"
        )
