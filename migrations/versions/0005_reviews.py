"""Append-only item reviews and optimistic review head."""

import sqlalchemy as sa
from alembic import op

revision = "0005_reviews"
down_revision = "0004_ollama"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "analyses", sa.Column("review_revision", sa.Integer, nullable=False, server_default="0")
    )
    op.create_table(
        "analysis_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("analysis_id", sa.String(36), sa.ForeignKey("analyses.id"), nullable=False),
        sa.Column("author_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("request_key", sa.String(36), nullable=False),
        sa.Column("request_json", sa.Text, nullable=False),
        sa.Column("item_index", sa.Integer, nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("comment", sa.Text, nullable=False),
        sa.Column("items_json", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("analysis_id", "revision", name="uq_review_revision"),
        sa.UniqueConstraint("analysis_id", "request_key", name="uq_review_request"),
        sa.CheckConstraint("revision > 0 AND item_index >= 0", name="ck_review_number"),
        sa.CheckConstraint(
            "action IN ('confirm', 'reject', 'correct', 'reset')", name="ck_review_action"
        ),
    )
    op.create_index("ix_analysis_reviews_analysis_id", "analysis_reviews", ["analysis_id"])


def downgrade():
    op.drop_table("analysis_reviews")
    op.drop_column("analyses", "review_revision")
