"""Human item review snapshots. Model output and source evidence are never overwritten."""

import json
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import insert, select, update

from .analysis import AnalysisError, KnowledgeItem
from .domain import VersionConflict
from .storage import NotFound, analyses, analysis_reviews, owners, utc


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: UUID
    expected_revision: int = Field(ge=0)
    item_index: int = Field(ge=0, le=29)
    action: Literal["confirm", "reject", "correct", "reset"]
    kind: KnowledgeItem.model_fields["kind"].annotation | None = None
    text: str | None = Field(default=None, min_length=1, max_length=3000)
    comment: str = Field(default="", max_length=3000)

    @model_validator(mode="after")
    def correction_fields(self):
        if self.action == "correct":
            if self.kind is None or self.text is None or not self.text.strip():
                raise ValueError("Для исправления нужны тип и непустая формулировка.")
        elif self.kind is not None or self.text is not None:
            raise ValueError("Тип и формулировка передаются только при исправлении.")
        return self


def initial_items(row):
    return [
        item | {"state": "unreviewed", "edited": False}
        for item in json.loads(row["knowledge_json"])
    ]


def current_items(conn, row):
    if not row["review_revision"]:
        return initial_items(row)
    raw = conn.execute(
        select(analysis_reviews.c.items_json).where(
            analysis_reviews.c.analysis_id == row["id"],
            analysis_reviews.c.revision == row["review_revision"],
        )
    ).scalar_one()
    return json.loads(raw)


def review_view(conn, row):
    items = current_items(conn, row)
    states = {item["state"] for item in items}
    state = "unreviewed"
    if states and states != {"unreviewed"}:
        state = "partial" if "unreviewed" in states else "reviewed"
        if states == {"confirmed"}:
            state = "confirmed"
        elif states == {"rejected"}:
            state = "rejected"
    return dict(review_revision=row["review_revision"], review_state=state, reviewed_items=items)


def event_view(row):
    return dict(
        id=row["id"],
        revision=row["revision"],
        author_id=row["author_id"],
        action=row["action"],
        item_index=row["item_index"],
        comment=row["comment"],
        items=json.loads(row["items_json"]),
        created_at=utc(row["created_at"]).isoformat(),
    )


class ReviewService:
    def __init__(self, store):
        self.store = store

    def owned(self, conn, owner, analysis_id):
        row = (
            conn.execute(
                select(analyses).where(
                    analyses.c.id == str(analysis_id), analyses.c.owner_id == owner
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise NotFound()
        return row

    def history(self, owner, analysis_id, offset=0, limit=25):
        with self.store.engine.connect() as conn:
            self.owned(conn, owner, analysis_id)
            rows = conn.execute(
                select(analysis_reviews)
                .where(analysis_reviews.c.analysis_id == str(analysis_id))
                .order_by(analysis_reviews.c.revision.desc())
                .offset(offset)
                .limit(limit + 1)
            )
            return [event_view(row) for row in rows.mappings()]

    def save(self, owner, analysis_id, body):
        request = body.model_dump_json()
        with self.store.engine.begin() as conn:
            conn.execute(select(owners.c.id).where(owners.c.id == owner).with_for_update()).first()
            row = self.owned(conn, owner, analysis_id)
            prior = (
                conn.execute(
                    select(analysis_reviews).where(
                        analysis_reviews.c.analysis_id == str(analysis_id),
                        analysis_reviews.c.request_key == str(body.request_key),
                    )
                )
                .mappings()
                .first()
            )
            if prior:
                if prior["request_json"] != request:
                    raise VersionConflict("Этот ключ повтора уже использован для другой проверки.")
                return event_view(prior)
            if row["status"] != "succeeded":
                raise AnalysisError(
                    "review_unavailable", "Нет успешного результата для проверки.", 409
                )
            items = current_items(conn, row)
            if body.item_index >= len(items):
                raise AnalysisError("review_item", "Пункт не найден.")
            item = items[body.item_index]
            if body.action == "correct":
                item.update(kind=body.kind, text=body.text, state="confirmed", edited=True)
            else:
                item["state"] = {
                    "confirm": "confirmed",
                    "reject": "rejected",
                    "reset": "unreviewed",
                }[body.action]
            # Compare-and-swap works on PostgreSQL and SQLite; failed updates roll back everything.
            changed = conn.execute(
                update(analyses)
                .where(
                    analyses.c.id == row["id"], analyses.c.review_revision == body.expected_revision
                )
                .values(review_revision=body.expected_revision + 1)
            )
            if changed.rowcount != 1:
                raise VersionConflict(
                    "Проверка уже изменена. Обновите результаты перед сохранением."
                )
            values = dict(
                id=str(uuid4()),
                analysis_id=row["id"],
                author_id=owner,
                revision=body.expected_revision + 1,
                request_key=str(body.request_key),
                request_json=request,
                item_index=body.item_index,
                action=body.action,
                comment=body.comment,
                items_json=json.dumps(items, ensure_ascii=False),
                created_at=datetime.now(UTC),
            )
            conn.execute(insert(analysis_reviews).values(**values))
            self.store.record(conn, owner, "review." + body.action, values["id"])
            return event_view(values)


def reviewed_markdown(run):
    hash_label = "извлечённого текста" if run.get("source_pdf") else "исходника"
    lines = [
        "# Проверка выводов человеком",
        "",
        f"Анализ: {run['id']}; исходная версия: {run['source_version_id']}.",
        f"SHA-256 {hash_label}: {run['source_hash']}",
        f"Редакция проверки: {run['review_revision']}; статус: {run['review_state']}.",
        "",
    ]
    labels = {"confirmed": "Подтверждено", "rejected": "Отклонено", "unreviewed": "Не проверено"}
    if run.get("source_pdf"):
        lines += [f"SHA-256 оригинального PDF: {run['source_pdf']['sha256']}", ""]
    for index, item in enumerate(run["reviewed_items"]):
        lines += [
            f"## {index + 1}. {item['kind']} — {labels[item['state']]}",
            "",
            "Автор формулировки: " + ("человек (исправлено)" if item["edited"] else "ИИ"),
            "",
            item["text"],
            "",
            f"Источник: символы {item['start']}–{item['end']} (с 0, конец исключён).",
            "",
            *("> " + line for line in item["quote"].splitlines()),
            "",
        ]
        if item.get("pages"):
            lines += ["Страницы PDF: " + ", ".join(map(str, item["pages"])) + ".", ""]
    return "\n".join(lines)
