"""Local Ollama embeddings: no redirects, proxies, downloads or cloud models."""

import json
import math
import re
import time
from datetime import UTC, datetime
from hashlib import sha256
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import insert, select, update

from .analysis import AnalysisError, NoRedirect
from .storage import owners, semantic_settings

EMBED_RULES = "qwen-retrieval-chunks-v2"
QUERY_INSTRUCTION = (
    "Instruct: Given a search query, retrieve relevant passages that answer the query\nQuery: "
)


def fingerprint(text):
    return sha256(text.encode("utf-8")).hexdigest()


def normalized(vector):
    if not isinstance(vector, list) or not 1 <= len(vector) <= 4096:
        raise ValueError("Invalid dimension")
    if any(
        isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
        for x in vector
    ):
        raise ValueError("Invalid values")
    norm = math.sqrt(sum(x * x for x in vector))
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError("Invalid norm")
    return [x / norm for x in vector]


class EmbeddingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    model: str = Field(default="qwen3-embedding:0.6b", min_length=1, max_length=200)
    local_url: str = Field(default="http://host.docker.internal:11434", max_length=300)

    @model_validator(mode="after")
    def local_only(self):
        url = urlparse(self.local_url)
        if (
            url.scheme != "http"
            or url.hostname not in ("localhost", "127.0.0.1", "::1", "host.docker.internal")
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path.rstrip("/")
            or not re.fullmatch(r"[A-Za-z0-9_.:/-]+", self.model)
            or self.model.endswith(":cloud")
        ):
            raise ValueError("Нужны локальный HTTP-адрес Ollama и установленная модель.")
        # Reject malformed/out-of-range ports before they reach the HTTP client.
        _ = url.port
        self.local_url = self.local_url.rstrip("/")
        return self


class EmbeddingPreferences:
    def __init__(self, store):
        self.store = store

    def get(self, owner):
        with self.store.engine.connect() as conn:
            row = (
                conn.execute(select(semantic_settings).where(semantic_settings.c.owner_id == owner))
                .mappings()
                .first()
            )
        return (
            EmbeddingInput(**{k: row[k] for k in ("enabled", "model", "local_url")})
            if row
            else EmbeddingInput()
        )

    def save(self, owner, body):
        with self.store.engine.begin() as conn:
            conn.execute(select(owners.c.id).where(owners.c.id == owner).with_for_update()).first()
            exists = conn.execute(
                select(semantic_settings.c.owner_id).where(semantic_settings.c.owner_id == owner)
            ).first()
            values = body.model_dump() | {"updated_at": datetime.now(UTC)}
            if exists:
                conn.execute(
                    update(semantic_settings)
                    .where(semantic_settings.c.owner_id == owner)
                    .values(**values)
                )
            else:
                conn.execute(insert(semantic_settings).values(owner_id=owner, **values))
            self.store.record(conn, owner, "settings.semantic", owner)
        return body.model_dump()


class LocalEmbeddings:
    def __init__(self, settings, deadline):
        self.settings = settings
        self.deadline = deadline
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.model_key = None

    def request(self, path, body=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise AnalysisError(
                "semantic_timeout",
                "Поиск превысил 120 секунд. Повтор продолжит заполнение кеша.",
                504,
            )
        request = Request(
            self.settings.local_url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
            method="POST" if body is not None else "GET",
        )
        try:
            with self.opener.open(request, timeout=min(remaining, 60)) as response:
                raw = response.read(2097153)
            if len(raw) > 2097152:
                raise ValueError()
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            raise AnalysisError(
                "embeddings_unavailable",
                "Локальная векторизация недоступна. Проверьте Ollama, адрес и модель; "
                "буквальный поиск доступен.",
                503,
            ) from None

    def identity(self):
        cfg = self.settings
        tags = self.request("/api/tags")
        entry = next(
            (item for item in tags.get("models", []) if item.get("name") == cfg.model), None
        )
        if not entry or not re.fullmatch(r"[a-f0-9]{64}", entry.get("digest", "")):
            raise AnalysisError(
                "embedding_not_installed",
                "Модель векторизации не установлена. Автоматическая загрузка отключена.",
                409,
            )
        model = self.request("/api/show", {"model": cfg.model})
        if (
            model.get("remote_host")
            or model.get("remote_model")
            or model.get("details", {}).get("format") != "gguf"
            or "embedding" not in model.get("capabilities", [])
        ):
            raise AnalysisError(
                "local_embedding_only", "Разрешены только локальные GGUF-модели векторизации.", 409
            )
        key = fingerprint(EMBED_RULES + cfg.model + entry["digest"])
        if self.model_key is not None and self.model_key != key:
            raise AnalysisError(
                "embedding_model_changed", "Модель изменилась во время поиска.", 409
            )
        self.model_key = key
        return key

    def embed(self, texts):
        self.identity()
        result = self.request(
            "/api/embed",
            {"model": self.settings.model, "input": texts, "truncate": False, "keep_alive": "5m"},
        )
        try:
            vectors = result["embeddings"]
            if len(vectors) != len(texts):
                raise ValueError()
            normalized_vectors = [normalized(vector) for vector in vectors]
            if len({len(vector) for vector in normalized_vectors}) != 1:
                raise ValueError()
            return normalized_vectors
        except (KeyError, TypeError, ValueError, OverflowError):
            raise AnalysisError(
                "invalid_embeddings",
                "Ollama вернула некорректные векторы; результаты не выданы.",
                503,
            ) from None
