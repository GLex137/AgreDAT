"""Owner preferences and encrypted OpenRouter key."""

import sqlalchemy as sa
from alembic import op

revision = "0003_provider_settings"
down_revision = "0002_analysis"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "provider_settings",
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), primary_key=True),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("profiles_json", sa.Text, nullable=False),
        sa.Column("token_ciphertext", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("provider IN ('openrouter', 'llama.cpp')", name="ck_settings_provider"),
    )


def downgrade():
    op.drop_table("provider_settings")
