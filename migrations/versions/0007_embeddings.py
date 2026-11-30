"""Owned, content-addressed cache for local semantic search."""

import sqlalchemy as sa
from alembic import op

revision = "0007_embeddings"
down_revision = "0006_pdf"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "semantic_settings",
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("local_url", sa.String(300), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "embedding_cache",
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), primary_key=True),
        sa.Column("model_key", sa.String(64), primary_key=True),
        sa.Column("text_hash", sa.String(64), primary_key=True),
        sa.Column("dimension", sa.Integer, nullable=False),
        sa.Column("vector_json", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("dimension > 0 AND dimension <= 4096", name="ck_embedding_dimension"),
    )


def downgrade():
    op.drop_table("embedding_cache")
    op.drop_table("semantic_settings")
