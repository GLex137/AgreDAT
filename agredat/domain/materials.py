"""Immutable source revisions. Saving never invokes an AI provider.

Repositories must atomically compare the persisted revision before replacing an aggregate.
Domain checks alone cannot prevent a concurrent database writer.
"""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from uuid import UUID, uuid4

from .errors import InvalidInput, VersionConflict
from .projects import Project, require_owner


class MaterialKind(StrEnum):
    TEXT = "text"
    MARKDOWN = "markdown"
    PDF = "pdf"


@dataclass(frozen=True, slots=True)
class PdfSource:
    file_id: str
    filename: str
    sha256: str
    size: int
    extractor: str
    pages: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True, slots=True)
class MaterialVersion:
    material_id: UUID
    number: int
    author_id: UUID
    text: str
    kind: MaterialKind
    title: str
    comment: str
    project_ids: frozenset[UUID]
    pdf_source: PdfSource | None = None
    parent_id: UUID | None = None
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def content_hash(self) -> str:
        """Exact UTF-8 content digest; context is deliberately tracked separately."""
        return sha256(self.text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Material:
    owner_id: UUID
    versions: tuple[MaterialVersion, ...]
    id: UUID

    @property
    def current(self) -> MaterialVersion:
        return self.versions[-1]

    @property
    def is_inbox(self) -> bool:
        return not self.current.project_ids

    def authorize(self, actor_id: UUID) -> None:
        require_owner(self.owner_id, actor_id)

    @classmethod
    def create(
        cls,
        *,
        actor_id: UUID,
        title: str,
        text: str,
        kind: MaterialKind = MaterialKind.TEXT,
        comment: str = "",
        projects: tuple[Project, ...] = (),
    ) -> "Material":
        title, kind, project_ids = _validate(actor_id, title, text, kind, projects)
        material_id = uuid4()
        version = MaterialVersion(
            material_id=material_id,
            number=1,
            author_id=actor_id,
            title=title,
            text=text,
            kind=kind,
            comment=comment,
            project_ids=project_ids,
        )
        return cls(owner_id=actor_id, versions=(version,), id=material_id)

    def revise(
        self,
        *,
        actor_id: UUID,
        expected_version_id: UUID,
        title: str,
        text: str,
        kind: MaterialKind,
        comment: str,
        projects: tuple[Project, ...],
    ) -> "Material":
        """Replace current context without changing or discarding prior revisions."""
        self.authorize(actor_id)
        previous = self.current
        if (previous.kind == MaterialKind.PDF or kind == MaterialKind.PDF) and (
            kind != previous.kind or text != previous.text
        ):
            raise InvalidInput(
                "Текст PDF неизменяем. Можно изменить название, комментарий и проекты."
            )
        if previous.id != expected_version_id:
            raise VersionConflict("Материал изменился. Обновите его перед сохранением.")
        title, kind, project_ids = _validate(actor_id, title, text, kind, projects)
        if (title, text, kind, comment, project_ids) == (
            previous.title,
            previous.text,
            previous.kind,
            previous.comment,
            previous.project_ids,
        ):
            return self
        version = MaterialVersion(
            material_id=self.id,
            number=previous.number + 1,
            author_id=actor_id,
            title=title,
            text=text,
            kind=kind,
            comment=comment,
            project_ids=project_ids,
            parent_id=previous.id,
            pdf_source=previous.pdf_source,
        )
        return replace(self, versions=(*self.versions, version))


def _validate(
    actor_id: UUID,
    title: str,
    text: str,
    kind: MaterialKind,
    projects: tuple[Project, ...],
) -> tuple[str, MaterialKind, frozenset[UUID]]:
    title = title.strip()
    if not title:
        raise InvalidInput("Укажите название материала.")
    if not text.strip():
        raise InvalidInput("Материал не должен быть пустым.")
    try:
        kind = MaterialKind(kind)
    except ValueError as exc:
        raise InvalidInput("Доступны текст, Markdown и текстовый PDF.") from exc
    for project in projects:
        project.authorize(actor_id)
    return title, kind, frozenset(project.id for project in projects)
