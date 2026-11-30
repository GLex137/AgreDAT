"""Deterministic retrieval, live scope, cache, race and failure contracts; no real network."""

import json
import time
from uuid import uuid4

import pytest
import test_analysis
from sqlalchemy import select
from test_analysis import login, material, run
from test_pdf import import_pdf, make_pdf
from test_reviews import decision

from agredat.analysis import AnalysisError
from agredat.embeddings import EmbeddingInput, LocalEmbeddings, normalized
from agredat.semantic import SemanticQuery, chunks
from agredat.storage import embedding_cache


class FakeEmbeddings:
    def __init__(self):
        self.calls = []
        self.key = "a" * 64
        self.on_embed = None

    def identity(self):
        return self.key

    def embed(self, texts):
        self.calls.extend(texts)
        if self.on_embed:
            callback, self.on_embed = self.on_embed, None
            callback()
        vectors = []
        for text in texts:
            text = text.lower()
            if any(word in text for word in ("автомобиль", "машина", "vehicle", "car")):
                vectors.append([1, 0, 0])
            elif any(word in text for word in ("сад", "дерево")):
                vectors.append([0, 1, 0])
            else:
                vectors.append([0, 0, 1])
        return vectors


@pytest.fixture
def semantic_context(settings):
    for client, app, provider, owner in test_analysis.context.__wrapped__(settings):
        embed = FakeEmbeddings()
        app.state.semantic.provider_factory = lambda cfg, deadline, embed=embed: embed
        yield client, app, provider, owner, embed


def search(client, q="автомобиль", **kwargs):
    response = client.post("/api/v1/search/semantic", json={"q": q, **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def test_retrieval_cache_paging_digest_and_scope(semantic_context):
    client, app, provider, owner, embed = semantic_context
    source = material(client, "Машина ожидает ремонта.")
    material(client, "Дерево в саду.")
    result = search(client)
    assert [item["material_id"] for item in result["items"]] == [source["id"]]
    hit = result["items"][0]
    assert hit["semantic"] is True and hit["score"] == 1
    assert hit["version_id"] == source["current"]["id"]
    assert source["current"]["text"][hit["start"] : hit["end"]] == hit["snippet"]["text"]
    assert result["new_vectors"] > 0
    calls = len(embed.calls)
    assert search(client)["new_vectors"] == 0 and len(embed.calls) == calls
    all_hits = search(client, min_score=0, limit=1)
    assert all_hits["next_offset"] == 1
    assert search(client, min_score=0, limit=1, offset=1)["next_offset"] is None
    embed.key = "b" * 64
    assert search(client)["new_vectors"] > 0
    with app.state.store.engine.connect() as conn:
        keys = set(conn.execute(select(embedding_cache.c.model_key)).scalars())
    assert keys == {"a" * 64, "b" * 64}
    assert provider.calls == 0


def test_review_revocation_correction_and_source_replacement(semantic_context):
    client, app, provider, owner, embed = semantic_context
    source = material(client)
    result = run(client, source).json()
    assert search(client, category="confirmed")["items"] == []
    assert (
        decision(client, result, "correct", kind="задача", text="Машина требует проверки")[
            0
        ].status_code
        == 200
    )
    hit = search(client, category="confirmed")["items"][0]
    assert hit["edited"] and hit["review_revision"] == 1
    assert source["current"]["text"][hit["start"] : hit["end"]] == hit["quote"]
    assert decision(client, result, "reset", 1)[0].status_code == 200
    assert search(client, category="confirmed")["items"] == []
    assert (
        decision(client, result, "correct", 2, kind="идея", text="Сад требует ухода")[0].status_code
        == 200
    )
    assert search(client, category="confirmed")["items"] == []
    assert search(client, "дерево", category="confirmed")["items"]
    assert decision(client, result, "reject", 3)[0].status_code == 200
    assert search(client, "дерево", category="confirmed")["items"] == []
    assert decision(client, result, "confirm", 4)[0].status_code == 200
    current = source["current"]
    response = client.put(
        f"/api/v1/materials/{source['id']}",
        json={
            "title": current["title"],
            "text": "Машина заменена",
            "expected_version_id": current["id"],
        },
    )
    assert response.status_code == 200
    assert search(client, "дерево", category="confirmed")["items"] == []
    assert search(client)["items"][0]["version_id"] == response.json()["current"]["id"]


def test_owner_project_inbox_isolation_and_settings(semantic_context):
    client, app, provider, owner, embed = semantic_context
    project = client.post(
        "/api/v1/projects", json={"request_key": str(uuid4()), "name": "Проект"}
    ).json()
    source = client.post(
        "/api/v1/materials",
        json={
            "request_key": str(uuid4()),
            "title": "Ремонт",
            "text": "Машина",
            "project_ids": [project["id"]],
        },
    ).json()
    assert search(client, project_id=project["id"])["items"][0]["material_id"] == source["id"]
    assert search(client, inbox=True)["items"] == []
    # Moving the material removes it from the project despite populated cache.
    body = {key: source["current"][key] for key in ("title", "text", "kind", "comment")}
    body.update(expected_version_id=source["current"]["id"], project_ids=[])
    assert client.put(f"/api/v1/materials/{source['id']}", json=body).status_code == 200
    assert search(client, project_id=project["id"])["items"] == []
    assert search(client, inbox=True)["items"]
    preferences = client.get("/api/v1/settings/semantic").json()
    assert (
        client.put("/api/v1/settings/semantic", json=preferences | {"enabled": False}).status_code
        == 200
    )
    assert client.post("/api/v1/search/semantic", json={"q": "автомобиль"}).status_code == 409
    app.state.store.seed_owner("other", test_analysis.PASSWORD)
    login(client, "other")
    assert client.get("/api/v1/settings/semantic").json()["enabled"] is True
    assert search(client)["items"] == []
    assert (
        client.post(
            "/api/v1/search/semantic", json={"q": "автомобиль", "project_id": project["id"]}
        ).status_code
        == 404
    )
    material(client, "Машина другого владельца")
    calls = len(embed.calls)
    assert search(client)["new_vectors"] > 0 and len(embed.calls) > calls
    with app.state.store.engine.connect() as conn:
        assert len(set(conn.execute(select(embedding_cache.c.owner_id)).scalars())) == 2


def test_mid_search_change_fails_and_lock_releases(semantic_context):
    client, app, provider, owner, embed = semantic_context
    source = material(client, "Машина")

    def revise():
        assert (
            client.put(
                f"/api/v1/materials/{source['id']}",
                json={
                    "title": "Изменено",
                    "text": "Дерево",
                    "expected_version_id": source["current"]["id"],
                },
            ).status_code
            == 200
        )

    embed.on_embed = revise
    response = client.post("/api/v1/search/semantic", json={"q": "автомобиль"})
    assert (
        response.status_code == 409
        and response.json()["error"]["code"] == "semantic_source_changed"
    )
    assert search(client)["items"] == []
    app.state.semantic.lock.acquire()
    try:
        assert client.post("/api/v1/search/semantic", json={"q": "автомобиль"}).status_code == 409
    finally:
        app.state.semantic.lock.release()
    assert search(client, "дерево")["items"]


def test_pdf_chunks_link_to_matching_page(semantic_context):
    client, app, provider, owner, embed = semantic_context
    response, _ = import_pdf(client, make_pdf(["Garden and tree.", "The car needs repair."]))
    assert response.status_code == 201
    hit = search(client, "vehicle")["items"][0]
    assert hit["pages"] == [2]
    assert response.json()["current"]["text"][hit["start"] : hit["end"]].startswith("The car")


def test_settings_validation_csrf_and_limits(semantic_context):
    client, app, provider, owner, embed = semantic_context
    for url in (
        "https://example.org",
        "http://127.0.0.1:11434/v1",
        "http://localhost/?token=x",
        "http://user:pass@localhost",
        "http://localhost:99999",
    ):
        assert client.put("/api/v1/settings/semantic", json={"local_url": url}).status_code == 422
    assert client.put("/api/v1/settings/semantic", json={"model": "model:cloud"}).status_code == 422
    assert (
        client.post(
            "/api/v1/search/semantic", json={"q": "автомобиль"}, headers={"X-CSRF-Token": "wrong"}
        ).status_code
        == 403
    )
    for body in (
        {"q": "  "},
        {"q": "abc", "category": "all_projects"},
        {"q": "abc", "min_score": float("inf")},
        {"q": "abc", "limit": 26},
    ):
        # httpx rejects non-finite JSON before sending; raw JSON lets API validate it.
        assert (
            client.post(
                "/api/v1/search/semantic",
                content=json.dumps(body),
                headers={"Content-Type": "application/json"},
            ).status_code
            == 422
        )
    material(client, "Машина " * 27000)
    with pytest.raises(AnalysisError, match="1000"):
        # Inject small chunks to exercise the bounded scope without thousands of materials.
        app.state.semantic.check_size([{}] * 1001)
    assert list(chunks("")) == []
    spans = list(chunks("x" * 2200))
    assert spans[0] == (0, 1000) and spans[-1][1] == 2200
    assert spans[1][0] < spans[0][1]
    client.cookies.clear()
    assert client.post("/api/v1/search/semantic", json={"q": "автомобиль"}).status_code == 401


class JsonResponse:
    def __init__(self, body):
        self.raw = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, size):
        return self.raw[:size]


def test_local_adapter_refuses_cloud_before_text_and_validates_vectors():
    provider = LocalEmbeddings(EmbeddingInput(), time.monotonic() + 60)
    requests = []

    class Opener:
        cloud = True

        def open(self, request, timeout):
            requests.append(request)
            if request.full_url.endswith("/api/tags"):
                return JsonResponse(
                    {"models": [{"name": "qwen3-embedding:0.6b", "digest": "a" * 64}]}
                )
            if request.full_url.endswith("/api/show"):
                return JsonResponse(
                    {
                        "details": {"format": "gguf"},
                        "capabilities": ["embedding"],
                        "remote_host": "cloud" if self.cloud else None,
                    }
                )
            return JsonResponse({"embeddings": [[3, 4]]})

    opener = Opener()
    provider.opener = opener
    with pytest.raises(AnalysisError) as error:
        provider.embed(["private test source"])
    assert error.value.code == "local_embedding_only"
    assert not any(b"private test source" in (request.data or b"") for request in requests)
    opener.cloud = False
    assert provider.embed(["test"])[0] == [0.6, 0.8]
    payload = json.loads(requests[-1].data)
    assert payload["truncate"] is False
    for vector in ([], [0, 0], [float("nan")], [True, 2]):
        with pytest.raises(ValueError):
            normalized(vector)
    provider.deadline = time.monotonic() - 1
    with pytest.raises(AnalysisError) as error:
        provider.identity()
    assert error.value.code == "semantic_timeout"


def test_invalid_model_response_and_changed_identity():
    provider = LocalEmbeddings(EmbeddingInput(), time.monotonic() + 60)
    provider.identity = lambda: "a" * 64
    provider.request = lambda path, body=None: {"embeddings": [[0, 0]]}
    with pytest.raises(AnalysisError) as error:
        provider.embed(["test"])
    assert error.value.code == "invalid_embeddings"
    assert SemanticQuery(q=" test ").q == "test"


def test_model_changes_before_cache_write_and_provider_failure(semantic_context):
    client, app, provider, owner, embed = semantic_context
    material(client, "Машина")
    embed.on_embed = lambda: setattr(embed, "key", "b" * 64)
    response = client.post("/api/v1/search/semantic", json={"q": "автомобиль"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "embedding_model_changed"
    with app.state.store.engine.connect() as conn:
        assert conn.execute(select(embedding_cache)).first() is None
    assert search(client)["items"]

    def failed(texts):
        raise AnalysisError("embeddings_unavailable", "Тестовый отказ", 503)

    embed.embed = failed
    assert client.post("/api/v1/search/semantic", json={"q": "новый запрос"}).status_code == 503
    assert client.get("/api/v1/search", params={"q": "машина"}).status_code == 200
