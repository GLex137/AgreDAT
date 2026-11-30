"""Durable source analysis, provenance and expense reservation."""

import sqlalchemy as sa
from alembic import op

revision = "0002_analysis"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "analyses",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("material_id", sa.String(36), sa.ForeignKey("materials.id"), nullable=False),
        sa.Column("source_version_id", sa.String(36), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("rules_version", sa.String(60), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("review_state", sa.String(20), nullable=False),
        sa.Column("markdown", sa.Text, nullable=False),
        sa.Column("knowledge_json", sa.Text, nullable=False),
        sa.Column("usage_json", sa.Text, nullable=False),
        sa.Column("reserved_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column("actual_usd", sa.Numeric(18, 8)),
        sa.Column("error_code", sa.String(50)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "source_version_id",
            "provider",
            "model",
            "rules_version",
            name="uq_analysis_source_config",
        ),
        sa.ForeignKeyConstraint(
            ["source_version_id", "material_id"],
            ["material_versions.id", "material_versions.material_id"],
            name="fk_analysis_source",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'unknown')", name="ck_analysis_status"
        ),
        sa.CheckConstraint(
            "reserved_usd >= 0 AND (actual_usd IS NULL OR actual_usd >= 0)", name="ck_analysis_cost"
        ),
    )
    op.create_index("ix_analyses_owner_id", "analyses", ["owner_id"])
    op.create_index("ix_analyses_material_id", "analyses", ["material_id"])


def downgrade():
    op.drop_table("analyses")
