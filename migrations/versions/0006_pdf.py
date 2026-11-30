"""Immutable PDF originals and per-version page provenance."""

import sqlalchemy as sa
from alembic import op

revision = "0006_pdf"
down_revision = "0005_reviews"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("material_versions") as batch:
        batch.drop_constraint("ck_version_kind", type_="check")
        batch.create_check_constraint("ck_version_kind", "kind IN ('text', 'markdown', 'pdf')")
    op.create_table(
        "pdf_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("owners.id"), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        sa.UniqueConstraint("owner_id", "sha256", name="uq_pdf_owner_hash"),
        sa.CheckConstraint("size > 0 AND size <= 5242880", name="ck_pdf_size"),
    )
    op.create_table(
        "pdf_sources",
        sa.Column(
            "version_id", sa.String(36), sa.ForeignKey("material_versions.id"), primary_key=True
        ),
        sa.Column("file_id", sa.String(36), sa.ForeignKey("pdf_files.id"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("pages_json", sa.Text, nullable=False),
        sa.Column("extractor", sa.String(100), nullable=False),
    )


def downgrade():
    # Only disposable databases without PDF materials support downgrade.
    if (
        op.get_bind()
        .execute(sa.text("SELECT 1 FROM material_versions WHERE kind='pdf' LIMIT 1"))
        .first()
    ):
        raise RuntimeError("PDF materials must be preserved; downgrade is not supported")
    op.drop_table("pdf_sources")
    op.drop_table("pdf_files")
    with op.batch_alter_table("material_versions") as batch:
        batch.drop_constraint("ck_version_kind", type_="check")
        batch.create_check_constraint("ck_version_kind", "kind IN ('text', 'markdown')")
