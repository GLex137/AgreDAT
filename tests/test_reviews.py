"""Review decisions, immutable evidence, replay and concurrent writers; no model network."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
import test_analysis
from alembic import command
from alembic.config import Config
from sqlalchemy import insert, select
from test_analysis import login, material, run

from agredat.analysis import ProviderFailure
from agredat.domain import VersionConflict
from agredat.reviews import ReviewInput
from agredat.security import hash_password
from agredat.storage import analyses, analysis_reviews, owners


@pytest.fixture
def review_context(settings):
    yield from test_analysis.context.__wrapped__(settings)


def decision(client, result, action="confirm", revision=0, **kwargs):
    body = dict(request_key=str(uuid4()), expected_revision=revision, item_index=0, action=action)
    body.update(kwargs)
    return client.post(f"/api/v1/analyses/{result['id']}/reviews", json=body), body


def latest(client, source):
    return client.get(f"/api/v1/materials/{source['id']}/analyses").json()["items"][0]


def test_review_lifecycle_preserves_original_and_exports(review_context):
    client, app, provider, owner = review_context
    source = material(client)
    result = run(client, source).json()
    saved, _ = decision(
        client,
        result,
        "correct",
        kind="задача",
        text="Проверить модель.",
        comment="Уточнение автора",
    )
    assert saved.status_code == 200
    changed = latest(client, source)
    assert changed["review_state"] == "confirmed"
    assert (
        client.get(f"/api/v1/materials/{source['id']}").json()["current"]["review_state"]
        == "confirmed"
    )
    assert changed["reviewed_items"][0]["edited"] is True
    assert changed["knowledge"] == result["knowledge"]
    assert changed["markdown"] == result["markdown"]
    for key in ("quote", "start", "end"):
        assert changed["reviewed_items"][0][key] == result["knowledge"][0][key]
    assert decision(client, result, "reject", 1)[0].status_code == 200
    assert latest(client, source)["review_state"] == "rejected"
    assert decision(client, result, "reset", 2)[0].status_code == 200
    assert latest(client, source)["review_state"] == "unreviewed"
    assert decision(client, result, "confirm", 3)[0].status_code == 200
    history = client.get(f"/api/v1/analyses/{result['id']}/reviews?limit=2").json()
    assert [event["revision"] for event in history["items"]] == [4, 3]
    assert history["next_offset"] == 2
    older = client.get(f"/api/v1/analyses/{result['id']}/reviews?offset=2").json()["items"]
    assert older[-1]["comment"] == "Уточнение автора"
    assert older[-1]["author_id"] == owner
    assert older[-1]["items"][0]["text"] == "Проверить модель."
    assert provider.calls == 1
    export = client.get(f"/api/v1/analyses/{result['id']}/reviewed-markdown")
    assert export.status_code == 200
    assert "Подтверждено" in export.text and "человек (исправлено)" in export.text
    assert source["current"]["id"] in export.text
    assert client.get(f"/api/v1/analyses/{result['id']}/markdown").text == result["markdown"]
    assert run(client, source).json()["review_revision"] == 4
    assert provider.calls == 1


def test_review_replay_conflict_validation_and_csrf(review_context):
    client, app, provider, owner = review_context
    source = material(client)
    result = run(client, source).json()
    response, body = decision(client, result)
    url = f"/api/v1/analyses/{result['id']}/reviews"
    assert client.post(url, json=body).json() == response.json()
    assert client.post(url, json=body | {"action": "reject"}).status_code == 409
    assert decision(client, result, "reject", 0)[0].status_code == 409
    assert decision(client, result, "correct", 1, kind="решение", text=" ")[0].status_code == 422
    assert (
        decision(client, result, "correct", 1, kind="несуществующий", text="x")[0].status_code
        == 422
    )
    assert (
        decision(client, result, "correct", 1, kind="идея", text="x", quote="изменить")[
            0
        ].status_code
        == 422
    )
    assert decision(client, result, "confirm", 1, item_index=1)[0].status_code == 422
    client.headers.pop("X-CSRF-Token")
    assert decision(client, result, "reject", 1)[0].status_code == 403
    assert len(client.get(url).json()["items"]) == 1


def test_review_owner_isolation_and_failed_attempt(review_context):
    client, app, provider, owner = review_context
    source = material(client)
    result = run(client, source).json()
    with app.state.store.engine.begin() as conn:
        conn.execute(
            insert(owners).values(
                id=str(uuid4()),
                name="other",
                password_hash=hash_password("test-password-only-for-isolated-tests"),
            )
        )
    login(client, "other")
    url = f"/api/v1/analyses/{result['id']}"
    assert decision(client, result)[0].status_code == 404
    assert client.get(url + "/reviews").status_code == 404
    assert client.get(url + "/reviewed-markdown").status_code == 404
    login(client)
    provider.failure = ProviderFailure("provider_http", False)
    failed = run(client, material(client)).json()
    assert decision(client, failed)[0].status_code == 409


def test_review_old_version_does_not_confirm_new_source(review_context):
    client, app, provider, owner = review_context
    source = material(client)
    result = run(client, source).json()
    body = {
        key: source["current"][key] for key in ("title", "text", "kind", "comment", "project_ids")
    }
    body.update(expected_version_id=source["current"]["id"], comment="Другой контекст")
    edited = client.put(f"/api/v1/materials/{source['id']}", json=body).json()
    new = run(client, edited).json()
    assert decision(client, result)[0].status_code == 200
    assert app.state.analysis.get(owner, UUID(result["id"]))["is_current"] is False
    assert app.state.analysis.get(owner, UUID(new["id"]))["review_state"] == "unreviewed"


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="PostgreSQL locking",
)
def test_concurrent_reviews_one_winner_and_replay(review_context):
    client, app, provider, owner = review_context
    result = run(client, material(client)).json()
    barrier = threading.Barrier(2)
    bodies = [
        ReviewInput(request_key=uuid4(), expected_revision=0, item_index=0, action=action)
        for action in ("confirm", "reject")
    ]

    def write(body):
        barrier.wait()
        try:
            return app.state.reviews.save(owner, UUID(result["id"]), body)
        except VersionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, bodies))
    assert sum(value is not None for value in results) == 1
    winner = next(index for index, value in enumerate(results) if value)
    assert app.state.reviews.save(owner, UUID(result["id"]), bodies[winner]) == results[winner]
    assert len(app.state.reviews.history(owner, UUID(result["id"]))) == 1


def test_review_migration_keeps_legacy_analysis(review_context):
    client, app, provider, owner = review_context
    result = run(client, material(client)).json()
    command.downgrade(Config("alembic.ini"), "0004_ollama")
    command.upgrade(Config("alembic.ini"), "head")
    preserved = app.state.analysis.get(owner, UUID(result["id"]))
    assert preserved["review_revision"] == 0
    assert preserved["markdown"] == result["markdown"]
    with app.state.store.engine.connect() as conn:
        assert (
            json.loads(conn.execute(select(analyses.c.knowledge_json)).scalar_one())
            == result["knowledge"]
        )
        assert conn.execute(select(analysis_reviews)).first() is None


def test_partial_review_retains_other_items_and_empty_result(review_context):
    client, app, provider, owner = review_context
    original = provider.complete

    def multiple(source):
        content, usage, cost = original(source)
        parsed = json.loads(content)
        parsed["items"].append(
            parsed["items"][0] | {"kind": "наблюдение", "text": "Возможность высказана."}
        )
        return json.dumps(parsed), usage, cost

    provider.complete = multiple
    source = material(client)
    result = run(client, source).json()
    assert decision(client, result)[0].status_code == 200
    changed = latest(client, source)
    assert changed["review_state"] == "partial"
    assert changed["reviewed_items"][1]["state"] == "unreviewed"
    assert decision(client, result, "reject", 1, item_index=1)[0].status_code == 200
    assert latest(client, source)["review_state"] == "reviewed"
    provider.complete = lambda source: ('{"summary":"Без пунктов", "items":[]}', {}, None)
    empty = run(client, material(client)).json()
    assert empty["review_state"] == "unreviewed"
    assert decision(client, empty)[0].status_code == 422
