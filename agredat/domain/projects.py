"""Project ownership. Sharing and roles will extend this policy in a later slice."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from .errors import AccessDenied, InvalidInput


def require_owner(owner_id: UUID, actor_id: UUID) -> None:
    if owner_id != actor_id:
        raise AccessDenied("Доступ к объекту запрещён.")


@dataclass(frozen=True, slots=True)
class Project:
    owner_id: UUID
    name: str
    description: str = ""
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        name = self.name.strip()
        if not name:
            raise InvalidInput("Укажите название проекта.")
        object.__setattr__(self, "name", name)

    def authorize(self, actor_id: UUID) -> None:
        require_owner(self.owner_id, actor_id)
