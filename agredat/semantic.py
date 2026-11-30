"""Derived local retrieval cache; live source/review scope is authoritative on every search."""

import json
import threading
import time
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import insert, select

from .analysis import AnalysisError
from .embeddings import (
    QUERY_INSTRUCTION,
    EmbeddingPreferences,
    LocalEmbeddings,
    fingerprint,
    normalized,
)
from .search import inbox_clause, project_clause, source_statement
from .storage import embedding_cache, owners


class SemanticQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(min_length=2, max_length=200)
    project_id: str | None = None
    inbox: bool = False
    category: str = "all"
    offset: int = Field(default=0, ge=0, le=1000)
    limit: int = Field(default=10, ge=1, le=25)
    min_score: float = Field(default=0.30, ge=0, le=1)

    @model_validator(mode="after")
    def scope(self):
        from uuid import UUID

        self.q = self.q.strip()
        if (
            len(self.q) < 2
            or (self.inbox and self.project_id)
            or self.category not in ("all", "source", "confirmed")
        ):
            raise ValueError("Проверьте фразу и область поиска.")
        if self.project_id:
            self.project_id = str(UUID(self.project_id))
        return self


def chunks(text, size=1000, overlap=120):
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if text[start:end].strip():
            yield start, end
        if end == len(text):
            break
        start = end - overlap


def dataset_key(documents):
    return fingerprint(json.dumps(documents, ensure_ascii=False, sort_keys=True))


class SemanticService:
    def __init__(self, store):
        self.store = store
        self.preferences = EmbeddingPreferences(store)
        self.provider_factory = LocalEmbeddings
        self.lock = threading.BoundedSemaphore(1)

    def documents(self, owner, request):
        statement = source_statement(owner)
        with self.store.engine.connect() as conn:
            if request.project_id:
                self.store.selected_projects(conn, owner, (request.project_id,))
                statement = statement.where(project_clause(request.project_id))
            if request.inbox:
                statement = statement.where(inbox_clause())
            rows = conn.execution_options(yield_per=20).execute(statement).mappings()
            result = []
            previous = None
            try:
                for row in rows:
                    base = dict(
                        material_id=row["material_id"],
                        version_id=row["version_id"],
                        version_number=row["number"],
                        title=row["title"],
                        format=row["kind"],
                        source_hash=row["content_hash"],
                    )
                    if previous != row["material_id"] and request.category != "confirmed":
                        for field in ("text", "title", "comment"):
                            text = row[field]
                            page_ranges = (
                                json.loads(row["pages_json"] or "[]") if field == "text" else []
                            )
                            spans = (
                                (
                                    (base + a, base + b)
                                    for _, base, end in page_ranges
                                    for a, b in chunks(text[base:end])
                                )
                                if page_ranges
                                else chunks(text)
                            )
                            for start, end in spans:
                                pages = [
                                    number
                                    for number, a, b in json.loads(row["pages_json"] or "[]")
                                    if field == "text" and a < end and b > start
                                ]
                                part = text[start:end]
                                result.append(
                                    base
                                    | dict(
                                        category="source",
                                        field=field,
                                        start=start,
                                        end=end,
                                        pages=pages,
                                        passage=part,
                                        embedding_text=part,
                                        group="source:" + row["material_id"],
                                    )
                                )
                                self.check_size(result)
                    previous = row["material_id"]
                    if row["items_json"] and request.category != "source":
                        for index, item in enumerate(json.loads(row["items_json"])):
                            if item["state"] != "confirmed":
                                continue
                            for a, b in chunks(item["text"]):
                                part = item["text"][a:b]
                                result.append(
                                    base
                                    | dict(
                                        category="confirmed",
                                        field="knowledge",
                                        passage=part,
                                        embedding_text=part,
                                        analysis_id=row["analysis_id"],
                                        item_index=index,
                                        review_revision=row["review_revision"],
                                        kind=item["kind"],
                                        edited=item["edited"],
                                        quote=item["quote"],
                                        start=item["start"],
                                        end=item["end"],
                                        pages=item.get("pages", []),
                                        group=f"confirmed:{row['analysis_id']}:{index}",
                                    )
                                )
                                self.check_size(result)
            finally:
                rows.close()
            return result

    @staticmethod
    def check_size(documents):
        if len(documents) > 1000:
            raise AnalysisError(
                "semantic_scope_large",
                "Область превышает 1000 фрагментов. Выберите проект или только "
                "подтверждённые пункты; данные не обрезаны.",
            )

    def vectors(self, owner, model_key, texts, provider):
        inputs = {fingerprint(text): text for text in texts}
        cache = {}
        hashes = list(inputs)
        with self.store.engine.connect() as conn:
            for start in range(0, len(hashes), 200):
                rows = conn.execute(
                    select(embedding_cache).where(
                        embedding_cache.c.owner_id == owner,
                        embedding_cache.c.model_key == model_key,
                        embedding_cache.c.text_hash.in_(hashes[start : start + 200]),
                    )
                ).mappings()
                for row in rows:
                    try:
                        vector = normalized(json.loads(row["vector_json"]))
                        if len(vector) != row["dimension"]:
                            raise ValueError()
                        cache[row["text_hash"]] = vector
                    except (ValueError, TypeError, OverflowError):
                        raise AnalysisError(
                            "embedding_cache_invalid",
                            "Кеш векторов повреждён; результаты не выданы.",
                            503,
                        ) from None
        missing = [key for key in hashes if key not in cache]
        for start in range(0, len(missing), 8):
            batch = missing[start : start + 8]
            vectors = provider.embed([inputs[key] for key in batch])
            if provider.identity() != model_key:
                raise AnalysisError(
                    "embedding_model_changed", "Модель изменилась при векторизации.", 409
                )
            if len(vectors) != len(batch):
                raise AnalysisError(
                    "invalid_embeddings", "Количество векторов не совпало с запросом.", 503
                )
            try:
                clean = [normalized(vector) for vector in vectors]
            except (ValueError, TypeError, OverflowError):
                raise AnalysisError(
                    "invalid_embeddings", "Получены некорректные векторы.", 503
                ) from None
            if len({len(v) for v in [*cache.values(), *clean]}) > 1:
                raise AnalysisError(
                    "embedding_dimension_changed",
                    "Размерность модели изменилась; обновите настройки модели.",
                    503,
                )
            with self.store.engine.begin() as conn:
                conn.execute(
                    select(owners.c.id).where(owners.c.id == owner).with_for_update()
                ).first()
                existing = set(
                    conn.execute(
                        select(embedding_cache.c.text_hash).where(
                            embedding_cache.c.owner_id == owner,
                            embedding_cache.c.model_key == model_key,
                            embedding_cache.c.text_hash.in_(batch),
                        )
                    ).scalars()
                )
                for key, vector in zip(batch, clean, strict=True):
                    if key not in existing:
                        conn.execute(
                            insert(embedding_cache).values(
                                owner_id=owner,
                                model_key=model_key,
                                text_hash=key,
                                dimension=len(vector),
                                vector_json=json.dumps(vector),
                                created_at=datetime.now(UTC),
                            )
                        )
                    cache[key] = vector
        if len({len(vector) for vector in cache.values()}) > 1:
            raise AnalysisError(
                "embedding_dimension_changed", "Векторы имеют разные размерности.", 503
            )
        return [cache[fingerprint(text)] for text in texts], len(missing)

    def search(self, owner, request):
        if not self.lock.acquire(blocking=False):
            raise AnalysisError(
                "semantic_busy",
                "Другой поиск по смыслу ещё выполняется. Повторите после завершения.",
                409,
            )
        try:
            return self.perform(owner, request)
        finally:
            self.lock.release()

    def perform(self, owner, request):
        config = self.preferences.get(owner)
        if not config.enabled:
            raise AnalysisError("semantic_disabled", "Поиск по смыслу выключен в настройках.", 409)
        documents = self.documents(owner, request)
        if not documents:
            return dict(
                items=[], next_offset=None, model=config.model, indexed_fragments=0, new_vectors=0
            )
        provider = self.provider_factory(config, time.monotonic() + 120)
        model_key = provider.identity()
        texts = [QUERY_INSTRUCTION + request.q, *(doc["embedding_text"] for doc in documents)]
        vectors, added = self.vectors(owner, model_key, texts, provider)
        if provider.identity() != model_key or config != self.preferences.get(owner):
            raise AnalysisError(
                "embedding_model_changed",
                "Модель или настройки изменились во время поиска. Повторите запрос.",
                409,
            )
        if dataset_key(self.documents(owner, request)) != dataset_key(documents):
            raise AnalysisError(
                "semantic_source_changed",
                "Материал или проверка изменились во время поиска. Обновите поиск.",
                409,
            )
        best = {}
        for doc, vector in zip(documents, vectors[1:], strict=True):
            score = max(-1.0, min(1.0, sum(a * b for a, b in zip(vectors[0], vector, strict=True))))
            if score < request.min_score:
                continue
            if doc["group"] not in best or score > best[doc["group"]][0]:
                best[doc["group"]] = (score, doc)
        ranked = sorted(best.values(), key=lambda pair: (-pair[0], pair[1]["group"]))
        hits = []
        for score, doc in ranked[request.offset : request.offset + request.limit]:
            hit = {
                key: value
                for key, value in doc.items()
                if key not in ("passage", "embedding_text", "group")
            }
            hit.update(
                score=round(score, 4),
                semantic=True,
                snippet=dict(
                    text=doc["passage"][:300],
                    start=0,
                    end=0,
                    leading=False,
                    trailing=len(doc["passage"]) > 300,
                ),
            )
            hits.append(hit)
        return dict(
            items=hits,
            next_offset=request.offset + request.limit
            if len(ranked) > request.offset + request.limit
            else None,
            model=config.model,
            model_key=model_key,
            indexed_fragments=len(documents),
            new_vectors=added,
        )
