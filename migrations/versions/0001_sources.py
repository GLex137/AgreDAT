"""Initial schema: sources, immutable revisions, ownership and sessions.

This schema snapshot deliberately does not import the evolving application metadata.
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "owners",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(256), nullable=False),
    )
    op.create_table(
        "sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("csrf_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sessions_owner_id", "sessions", ["owner_id"])
    op.create_table(
        "projects",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_key", sa.String(36), nullable=False),
        sa.UniqueConstraint("owner_id", "request_key", name="uq_project_request"),
    )
    op.create_index("ix_projects_owner_id", "projects", ["owner_id"])
    op.create_table(
        "materials",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("current_version_id", sa.String(36), nullable=False),
        sa.Column("request_key", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", "request_key", name="uq_material_request"),
    )
    op.create_index("ix_materials_owner_id", "materials", ["owner_id"])
    op.create_table(
        "material_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("material_id", sa.String(36), sa.ForeignKey("materials.id"), nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("author_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("parent_id", sa.String(36), sa.ForeignKey("material_versions.id")),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("comment", sa.Text, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("material_id", "number", name="uq_material_version"),
        sa.UniqueConstraint("id", "material_id", name="uq_version_identity"),
        sa.CheckConstraint("number > 0", name="ck_version_number"),
        sa.CheckConstraint("kind IN ('text', 'markdown')", name="ck_version_kind"),
    )
    op.create_index("ix_material_versions_material_id", "material_versions", ["material_id"])
    with op.batch_alter_table("materials") as batch:
        batch.create_foreign_key(
            "fk_material_head",
            "material_versions",
            ["current_version_id", "id"],
            ["id", "material_id"],
            deferrable=True,
            initially="DEFERRED",
        )
    op.create_table(
        "version_projects",
        sa.Column(
            "version_id", sa.String(36), sa.ForeignKey("material_versions.id"), primary_key=True
        ),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id"), primary_key=True),
    )
    op.create_index("ix_version_projects_project_id", "version_projects", ["project_id"])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("object_id", sa.String(36)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_events_owner_id", "audit_events", ["owner_id"])


def downgrade():
    # Only use on an empty test database. For real data, restore a verified backup.
    with op.batch_alter_table("materials") as batch:
        batch.drop_constraint("fk_material_head", type_="foreignkey")
    for table in (
        "audit_events",
        "version_projects",
        "material_versions",
        "materials",
        "projects",
        "sessions",
        "owners",
    ):
        op.drop_table(table)
