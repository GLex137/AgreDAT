"""SQL adapter for projects/materials. Domain rules remain in agredat.domain."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    event,
    insert,
    select,
    update,
)

from .domain import Material, MaterialKind, MaterialVersion, Project, VersionConflict
from .domain.errors import InvalidInput
from .domain.materials import PdfSource
from .security import digest, hash_password

metadata = MetaData()
owners = Table(
    "owners",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String(100), nullable=False, unique=True),
    Column("password_hash", String(256), nullable=False),
)
sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("owner_id", ForeignKey("owners.id"), nullable=False, index=True),
    Column("csrf_hash", String(64), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)
projects = Table(
    "projects",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", ForeignKey("owners.id"), nullable=False, index=True),
    Column("name", String(200), nullable=False),
    Column("description", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("request_key", String(36), nullable=False),
    UniqueConstraint("owner_id", "request_key", name="uq_project_request"),
)
materials = Table(
    "materials",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", ForeignKey("owners.id"), nullable=False, index=True),
    Column("current_version_id", String(36), nullable=False),
    Column("request_key", String(36), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("owner_id", "request_key", name="uq_material_request"),
    ForeignKeyConstraint(
        ["current_version_id", "id"],
        ["material_versions.id", "material_versions.material_id"],
        name="fk_material_head",
        use_alter=True,
        deferrable=True,
        initially="DEFERRED",
    ),
)
versions = Table(
    "material_versions",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("material_id", ForeignKey("materials.id"), nullable=False, index=True),
    Column("number", Integer, nullable=False),
    Column("author_id", ForeignKey("owners.id"), nullable=False),
    Column("parent_id", ForeignKey("material_versions.id")),
    Column("title", String(200), nullable=False),
    Column("text", Text, nullable=False),
    Column("kind", String(20), nullable=False),
    Column("comment", Text, nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("material_id", "number", name="uq_material_version"),
    UniqueConstraint("id", "material_id", name="uq_version_identity"),
    CheckConstraint("number > 0", name="ck_version_number"),
    CheckConstraint("kind IN ('text', 'markdown', 'pdf')", name="ck_version_kind"),
)
links = Table(
    "version_projects",
    metadata,
    Column("version_id", ForeignKey("material_versions.id"), primary_key=True),
    Column("project_id", ForeignKey("projects.id"), primary_key=True, index=True),
)
audit = Table(
    "audit_events",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", ForeignKey("owners.id"), nullable=False, index=True),
    Column("action", String(100), nullable=False),
    Column("object_id", String(36)),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


analyses = Table(
    "analyses",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", ForeignKey("owners.id"), nullable=False, index=True),
    Column("material_id", ForeignKey("materials.id"), nullable=False, index=True),
    Column("source_version_id", String(36), nullable=False),
    Column("source_hash", String(64), nullable=False),
    Column("provider", String(30), nullable=False),
    Column("model", String(200), nullable=False),
    Column("rules_version", String(60), nullable=False),
    Column("status", String(20), nullable=False),
    Column("review_state", String(20), nullable=False, default="unreviewed"),
    Column("review_revision", Integer, nullable=False, default=0, server_default="0"),
    Column("markdown", Text, nullable=False, default=""),
    Column("knowledge_json", Text, nullable=False, default="[]"),
    Column("usage_json", Text, nullable=False, default="{}"),
    Column("reserved_usd", Numeric(18, 8), nullable=False),
    Column("actual_usd", Numeric(18, 8)),
    Column("error_code", String(50)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    UniqueConstraint(
        "source_version_id", "provider", "model", "rules_version", name="uq_analysis_source_config"
    ),
    ForeignKeyConstraint(
        ["source_version_id", "material_id"],
        ["material_versions.id", "material_versions.material_id"],
        name="fk_analysis_source",
    ),
    CheckConstraint(
        "status IN ('running', 'succeeded', 'failed', 'unknown')", name="ck_analysis_status"
    ),
    CheckConstraint(
        "reserved_usd >= 0 AND (actual_usd IS NULL OR actual_usd >= 0)", name="ck_analysis_cost"
    ),
)


pdf_files = Table(
    "pdf_files",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", ForeignKey("owners.id"), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("size", Integer, nullable=False),
    Column("data", LargeBinary, nullable=False),
    UniqueConstraint("owner_id", "sha256", name="uq_pdf_owner_hash"),
    CheckConstraint("size > 0 AND size <= 5242880", name="ck_pdf_size"),
)
pdf_sources = Table(
    "pdf_sources",
    metadata,
    Column("version_id", ForeignKey("material_versions.id"), primary_key=True),
    Column("file_id", ForeignKey("pdf_files.id"), nullable=False),
    Column("filename", String(255), nullable=False),
    Column("pages_json", Text, nullable=False),
    Column("extractor", String(100), nullable=False),
)


analysis_reviews = Table(
    "analysis_reviews",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("analysis_id", ForeignKey("analyses.id"), nullable=False, index=True),
    Column("author_id", ForeignKey("owners.id"), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("request_key", String(36), nullable=False),
    Column("request_json", Text, nullable=False),
    Column("item_index", Integer, nullable=False),
    Column("action", String(20), nullable=False),
    Column("comment", Text, nullable=False),
    Column("items_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("analysis_id", "revision", name="uq_review_revision"),
    UniqueConstraint("analysis_id", "request_key", name="uq_review_request"),
    CheckConstraint("revision > 0 AND item_index >= 0", name="ck_review_number"),
    CheckConstraint("action IN ('confirm', 'reject', 'correct', 'reset')", name="ck_review_action"),
)


provider_settings = Table(
    "provider_settings",
    metadata,
    Column("owner_id", ForeignKey("owners.id"), primary_key=True),
    Column("provider", String(30), nullable=False),
    Column("profiles_json", Text, nullable=False),
    Column("token_ciphertext", Text),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(
        "provider IN ('openrouter', 'llama.cpp', 'ollama')", name="ck_settings_provider"
    ),
)


semantic_settings = Table(
    "semantic_settings",
    metadata,
    Column("owner_id", ForeignKey("owners.id"), primary_key=True),
    Column("enabled", Boolean, nullable=False),
    Column("model", String(200), nullable=False),
    Column("local_url", String(300), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


embedding_cache = Table(
    "embedding_cache",
    metadata,
    Column("owner_id", ForeignKey("owners.id"), primary_key=True),
    Column("model_key", String(64), primary_key=True),
    Column("text_hash", String(64), primary_key=True),
    Column("dimension", Integer, nullable=False),
    Column("vector_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("dimension > 0 AND dimension <= 4096", name="ck_embedding_dimension"),
)


class NotFound(Exception):
    pass


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def project_domain(row):
    return Project(
        id=UUID(row["id"]),
        owner_id=UUID(row["owner_id"]),
        name=row["name"],
        description=row["description"],
        created_at=utc(row["created_at"]),
    )


class Store:
    def __init__(self, url):
        self.engine = create_engine(url, pool_pre_ping=True)
        if self.engine.dialect.name == "sqlite":

            @event.listens_for(self.engine, "connect")
            def enforce_foreign_keys(connection, record):
                connection.execute("PRAGMA foreign_keys=ON")

    def seed_owner(self, name, password):
        with self.engine.begin() as conn:
            if conn.execute(select(owners.c.id).where(owners.c.name == name)).first() is None:
                conn.execute(
                    insert(owners).values(
                        id=str(uuid4()), name=name, password_hash=hash_password(password)
                    )
                )

    def owner_credentials(self, name):
        with self.engine.connect() as conn:
            return conn.execute(select(owners).where(owners.c.name == name)).mappings().first()

    def start_session(self, owner, token, csrf):
        with self.engine.begin() as conn:
            conn.execute(delete(sessions).where(sessions.c.expires_at < datetime.now(UTC)))
            conn.execute(
                insert(sessions).values(
                    token_hash=digest(token),
                    owner_id=owner,
                    csrf_hash=digest(csrf),
                    expires_at=datetime.now(UTC) + timedelta(hours=12),
                )
            )
            self.record(conn, owner, "login")

    def session(self, token):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    select(sessions).where(
                        sessions.c.token_hash == digest(token),
                        sessions.c.expires_at > datetime.now(UTC),
                    )
                )
                .mappings()
                .first()
            )

    def end_session(self, token):
        with self.engine.begin() as conn:
            conn.execute(delete(sessions).where(sessions.c.token_hash == digest(token)))

    @staticmethod
    def record(conn, owner, action, object_id=None):
        conn.execute(
            insert(audit).values(
                id=str(uuid4()),
                owner_id=owner,
                action=action,
                object_id=object_id,
                created_at=datetime.now(UTC),
            )
        )

    def create_project(self, owner, request):
        with self.engine.begin() as conn:
            # Serializes idempotent creates for an owner, including different request keys.
            conn.execute(select(owners.c.id).where(owners.c.id == owner).with_for_update()).first()
            existing = (
                conn.execute(
                    select(projects).where(
                        projects.c.owner_id == owner,
                        projects.c.request_key == str(request.request_key),
                    )
                )
                .mappings()
                .first()
            )
            if existing:
                if (existing["name"], existing["description"]) != (
                    request.name.strip(),
                    request.description,
                ):
                    raise VersionConflict("Ключ запроса уже использован с другими данными.")
                return project_domain(existing)
            project = Project(
                owner_id=UUID(owner), name=request.name, description=request.description
            )
            conn.execute(
                insert(projects).values(
                    id=str(project.id),
                    owner_id=owner,
                    name=project.name,
                    description=project.description,
                    created_at=project.created_at,
                    request_key=str(request.request_key),
                )
            )
            self.record(conn, owner, "project.create", str(project.id))
            return project

    def list_projects(self, owner, offset, limit):
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(projects)
                .where(projects.c.owner_id == owner)
                .order_by(projects.c.created_at, projects.c.id)
                .offset(offset)
                .limit(limit + 1)
            )
            return [project_domain(row) for row in rows.mappings()]

    def selected_projects(self, conn, owner, ids):
        result = []
        for project_id in set(ids):
            row = (
                conn.execute(
                    select(projects).where(
                        projects.c.id == str(project_id), projects.c.owner_id == owner
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise NotFound()
            result.append(project_domain(row))
        return tuple(result)

    def write_version(self, conn, version):
        conn.execute(
            insert(versions).values(
                id=str(version.id),
                material_id=str(version.material_id),
                number=version.number,
                author_id=str(version.author_id),
                parent_id=str(version.parent_id) if version.parent_id else None,
                title=version.title,
                text=version.text,
                kind=version.kind.value,
                comment=version.comment,
                content_hash=version.content_hash,
                created_at=version.created_at,
            )
        )
        if version.project_ids:
            conn.execute(
                insert(links),
                [
                    {"version_id": str(version.id), "project_id": str(project_id)}
                    for project_id in version.project_ids
                ],
            )

    def load(self, conn, owner, material_id, lock=False):
        query = select(materials).where(
            materials.c.id == str(material_id), materials.c.owner_id == owner
        )
        row = conn.execute(query.with_for_update() if lock else query).mappings().first()
        if row is None:
            raise NotFound()
        history = []
        for version in conn.execute(
            select(versions).where(versions.c.material_id == row["id"]).order_by(versions.c.number)
        ).mappings():
            pdf = (
                conn.execute(
                    select(pdf_sources, pdf_files.c.sha256, pdf_files.c.size)
                    .join(pdf_files)
                    .where(pdf_sources.c.version_id == version["id"], pdf_files.c.owner_id == owner)
                )
                .mappings()
                .first()
                if version["kind"] == "pdf"
                else None
            )
            ids = conn.execute(
                select(links.c.project_id).where(links.c.version_id == version["id"])
            ).scalars()
            history.append(
                MaterialVersion(
                    id=UUID(version["id"]),
                    material_id=UUID(row["id"]),
                    number=version["number"],
                    author_id=UUID(version["author_id"]),
                    parent_id=UUID(version["parent_id"]) if version["parent_id"] else None,
                    title=version["title"],
                    text=version["text"],
                    kind=MaterialKind(version["kind"]),
                    comment=version["comment"],
                    project_ids=frozenset(UUID(x) for x in ids),
                    created_at=utc(version["created_at"]),
                    pdf_source=PdfSource(
                        file_id=pdf["file_id"],
                        filename=pdf["filename"],
                        sha256=pdf["sha256"],
                        size=pdf["size"],
                        extractor=pdf["extractor"],
                        pages=tuple(tuple(page) for page in json.loads(pdf["pages_json"])),
                    )
                    if pdf
                    else None,
                )
            )
        return Material(id=UUID(row["id"]), owner_id=UUID(owner), versions=tuple(history))

    def get_material(self, owner, material_id):
        with self.engine.begin() as conn:
            # Keep head and history consistent with simultaneous revisions.
            return self.load(conn, owner, material_id, lock=True)

    def save_material(self, owner, request, material_id=None, *, pdf_payload=None):
        if material_id is None and request.kind == MaterialKind.PDF and pdf_payload is None:
            raise InvalidInput("PDF создаётся через импорт оригинального файла.")
        with self.engine.begin() as conn:
            selected = self.selected_projects(conn, owner, request.project_ids)
            arguments = dict(
                actor_id=UUID(owner),
                title=request.title,
                text=request.text,
                kind=request.kind,
                comment=request.comment,
                projects=selected,
            )
            if material_id is None:
                conn.execute(
                    select(owners.c.id).where(owners.c.id == owner).with_for_update()
                ).first()
                existing = conn.execute(
                    select(materials.c.id).where(
                        materials.c.owner_id == owner,
                        materials.c.request_key == str(request.request_key),
                    )
                ).scalar_one_or_none()
                if existing:
                    stored = self.load(conn, owner, existing)
                    first = stored.versions[0]
                    if (first.title, first.text, first.kind, first.comment, first.project_ids) != (
                        request.title.strip(),
                        request.text,
                        request.kind,
                        request.comment,
                        frozenset(request.project_ids),
                    ):
                        raise VersionConflict("Ключ запроса уже использован с другими данными.")
                    if pdf_payload and (
                        not first.pdf_source
                        or (first.pdf_source.sha256, first.pdf_source.filename)
                        != (pdf_payload["sha256"], pdf_payload["filename"])
                    ):
                        raise VersionConflict("Ключ запроса уже использован для другого PDF.")
                    return stored
                result = Material.create(**arguments)
                conn.execute(
                    insert(materials).values(
                        id=str(result.id),
                        owner_id=owner,
                        current_version_id=str(result.current.id),
                        request_key=str(request.request_key),
                        created_at=result.current.created_at,
                    )
                )
            else:
                current = self.load(conn, owner, material_id, lock=True)
                result = current.revise(
                    expected_version_id=request.expected_version_id, **arguments
                )
                if result is current:
                    return current
                conn.execute(
                    update(materials)
                    .where(materials.c.id == str(result.id))
                    .values(current_version_id=str(result.current.id))
                )
            self.write_version(conn, result.current)
            if pdf_payload:
                file_id = conn.execute(
                    select(pdf_files.c.id).where(
                        pdf_files.c.owner_id == owner, pdf_files.c.sha256 == pdf_payload["sha256"]
                    )
                ).scalar_one_or_none()
                if file_id is None:
                    file_id = str(uuid4())
                    conn.execute(
                        insert(pdf_files).values(
                            id=file_id,
                            owner_id=owner,
                            sha256=pdf_payload["sha256"],
                            size=len(pdf_payload["data"]),
                            data=pdf_payload["data"],
                        )
                    )
                conn.execute(
                    insert(pdf_sources).values(
                        version_id=str(result.current.id),
                        file_id=file_id,
                        filename=pdf_payload["filename"],
                        pages_json=json.dumps(pdf_payload["pages"]),
                        extractor=pdf_payload["extractor"],
                    )
                )
            elif result.current.pdf_source:
                pdf = result.current.pdf_source
                conn.execute(
                    insert(pdf_sources).values(
                        version_id=str(result.current.id),
                        file_id=pdf.file_id,
                        filename=pdf.filename,
                        pages_json=json.dumps(pdf.pages),
                        extractor=pdf.extractor,
                    )
                )
            self.record(
                conn,
                owner,
                "material.create" if material_id is None else "material.revise",
                str(result.id),
            )
            return result

    def list_materials(self, owner, offset, limit, project_id=None, inbox=False):
        with self.engine.connect() as conn:
            query = select(materials.c.id).where(materials.c.owner_id == owner)
            linked = select(links.c.version_id).where(
                links.c.version_id == materials.c.current_version_id
            )
            if project_id:
                self.selected_projects(conn, owner, (project_id,))
                query = query.where(linked.where(links.c.project_id == str(project_id)).exists())
            if inbox:
                query = query.where(~linked.exists())
            ids = (
                conn.execute(
                    query.order_by(materials.c.created_at.desc(), materials.c.id)
                    .offset(offset)
                    .limit(limit + 1)
                )
                .scalars()
                .all()
            )
            return [self.load(conn, owner, material_id) for material_id in ids]
