"""Real HTTP contracts and migrations; optional PostgreSQL verification via TEST_DATABASE_URL."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from agredat.api import create_app
from agredat.security import hash_password
from agredat.storage import metadata, owners, versions

PASSWORD = "test-password-only-for-isolated-tests"


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
        yield client


def login(client):
    response = client.post("/api/v1/auth/login", json={"name": "owner", "password": PASSWORD})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = client.cookies["agredat_csrf"]
    return response.json()["owner_id"]


def project(client, **fields):
    body = {"request_key": str(uuid4()), "name": "Проект", **fields}
    response = client.post("/api/v1/projects", json=body)
    assert response.status_code == 201, response.text
    return response.json(), body


def material(client, **fields):
    body = {"request_key": str(uuid4()), "title": "Материал", "text": "Исходный текст", **fields}
    response = client.post("/api/v1/materials", json=body)
    assert response.status_code == 201, response.text
    return response.json(), body


def revision(source, **changes):
    return {
        key: source["current"][key] for key in ("title", "text", "kind", "comment", "project_ids")
    } | {
        "expected_version_id": source["current"]["id"],
        **changes,
    }


def test_auth_required_and_login_errors_do_not_echo_password(client):
    assert client.get("/api/v1/materials").status_code == 401
    response = client.post("/api/v1/auth/login", json={"name": "owner", "password": "bad"})
    assert response.status_code == 401
    assert "bad" not in response.text
    assert client.get("/").status_code == 200


def test_login_cookie_csrf_origin_and_logout(client):
    login(client)
    assert (
        "HttpOnly"
        in client.post("/api/v1/auth/login", json={"name": "owner", "password": PASSWORD}).headers[
            "set-cookie"
        ]
    )
    client.headers["X-CSRF-Token"] = client.cookies["agredat_csrf"]
    body = {"request_key": str(uuid4()), "name": "Проект"}
    assert (
        client.post("/api/v1/projects", json=body, headers={"X-CSRF-Token": "wrong"}).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/projects", json=body, headers={"Origin": "https://other.invalid"}
        ).status_code
        == 403
    )
    assert client.post("/api/v1/auth/logout", json={}).status_code == 200
    assert client.get("/api/v1/projects").status_code == 401


def test_text_saved_without_ai_preserved_repeated_and_revised(client):
    login(client)
    text = "  # Мысль\r\nВозможно, добавим.  \r\n"
    source, body = material(client, text=text, kind="markdown")
    repeated = client.post("/api/v1/materials", json=body).json()
    assert repeated["id"] == source["id"]
    assert len(repeated["versions"]) == 1
    assert source["current"]["text"] == text
    assert source["current"]["processing_state"] == "saved"
    changed = client.put(
        "/api/v1/materials/" + source["id"], json=revision(source, text="Исправлено")
    ).json()
    assert changed["versions"][0]["text"] == text
    assert len(changed["versions"]) == 2
    assert changed["current"]["parent_id"] == source["current"]["id"]
    assert (
        client.put(
            "/api/v1/materials/" + source["id"], json=revision(source, text="Устарело")
        ).status_code
        == 409
    )
    no_op = client.put("/api/v1/materials/" + source["id"], json=revision(changed)).json()
    assert len(no_op["versions"]) == 2


def test_project_inbox_multi_link_and_context_revision(client):
    login(client)
    first, _ = project(client, name="Первый")
    second, _ = project(client, name="Второй")
    source, _ = material(client)
    linked = client.put(
        "/api/v1/materials/" + source["id"],
        json=revision(source, project_ids=[first["id"], second["id"]]),
    ).json()
    assert linked["current"]["content_hash"] == source["current"]["content_hash"]
    assert not client.get("/api/v1/materials?inbox=true").json()["items"]
    for item in (first, second):
        assert len(client.get("/api/v1/materials?project_id=" + item["id"]).json()["items"]) == 1
    unlinked = client.put(
        "/api/v1/materials/" + source["id"], json=revision(linked, project_ids=[])
    ).json()
    assert unlinked["is_inbox"]
    assert len(client.get("/api/v1/materials?inbox=true").json()["items"]) == 1


def test_idempotency_key_cannot_be_reused_for_other_content(client):
    login(client)
    source, body = material(client)
    assert client.post("/api/v1/materials", json=body | {"text": "Другое"}).status_code == 409
    first, body = project(client)
    assert client.post("/api/v1/projects", json=body).json()["id"] == first["id"]
    assert client.post("/api/v1/projects", json=body | {"name": "Другое"}).status_code == 409


def test_lists_are_paginated_and_validated(client):
    login(client)
    for number in range(3):
        material(client, title=str(number))
    first = client.get("/api/v1/materials?limit=2").json()
    second = client.get("/api/v1/materials?limit=2&offset=2").json()
    assert len(first["items"]) == 2
    assert first["next_offset"] == 2
    assert len(second["items"]) == 1
    assert second["next_offset"] is None
    assert not set(x["id"] for x in first["items"]) & set(x["id"] for x in second["items"])
    assert client.get("/api/v1/materials?offset=-1").status_code == 422
    assert client.get("/api/v1/materials?limit=500").status_code == 422


def test_forbidden_objects_are_not_revealed(client):
    login(client)
    foreign_id = str(uuid4())
    with client.app.state.store.engine.begin() as conn:
        conn.execute(
            insert(owners).values(
                id=foreign_id, name="foreign", password_hash=hash_password(PASSWORD)
            )
        )
    foreign_client = TestClient(client.app)
    with foreign_client:
        response = foreign_client.post(
            "/api/v1/auth/login", json={"name": "foreign", "password": PASSWORD}
        )
        assert response.status_code == 200
        foreign_client.headers["X-CSRF-Token"] = foreign_client.cookies["agredat_csrf"]
        foreign_project, _ = project(foreign_client)
        foreign_material, _ = material(foreign_client)
        assert client.get("/api/v1/materials/" + foreign_material["id"]).status_code == 404
        assert (
            client.put(
                "/api/v1/materials/" + foreign_material["id"], json=revision(foreign_material)
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v1/materials",
                json={
                    "request_key": str(uuid4()),
                    "title": "Мой",
                    "text": "Мой",
                    "project_ids": [foreign_project["id"]],
                },
            ).status_code
            == 404
        )
        assert (
            client.get("/api/v1/materials?project_id=" + foreign_project["id"]).status_code == 404
        )
        assert not client.get("/api/v1/projects").json()["items"]


def test_validation_size_content_type_and_error_format(client):
    login(client)
    for fields in ({"text": "  "}, {"text": "x" * 200001}, {"kind": "pdf"}):
        response = client.post(
            "/api/v1/materials",
            json={"request_key": str(uuid4()), "title": "Текст", "text": "Текст", **fields},
        )
        assert response.status_code == 422
        assert "message" in response.json()["error"]
    assert (
        client.post(
            "/api/v1/materials", content="x" * 1048577, headers={"Content-Type": "application/json"}
        ).status_code
        == 413
    )
    assert (
        client.post(
            "/api/v1/projects",
            content="name=test",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ).status_code
        == 415
    )
    response = client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert PASSWORD not in response.text


def test_login_rate_limit(client):
    for _ in range(10):
        assert (
            client.post("/api/v1/auth/login", json={"name": "owner", "password": "bad"}).status_code
            == 401
        )
    assert (
        client.post("/api/v1/auth/login", json={"name": "owner", "password": "bad"}).status_code
        == 429
    )


def test_restart_retains_owner_original_and_history(client, settings):
    owner_id = login(client)
    source, _ = material(client)
    client.put("/api/v1/materials/" + source["id"], json=revision(source, comment="Новый контекст"))
    with TestClient(create_app(settings)) as restarted:
        assert login(restarted) == owner_id
        restored = restarted.get("/api/v1/materials/" + source["id"]).json()
        assert restored["versions"][0]["text"] == "Исходный текст"
        assert len(restored["versions"]) == 2


def test_schema_health_and_security_headers(client):
    assert client.get("/health/ready").status_code == 200
    assert client.get("/health/live").status_code == 200
    assert client.get("/api/v1/schema").status_code == 401
    login(client)
    assert "/api/v1/materials" in client.get("/api/v1/schema").json()["paths"]
    response = client.get("/app.js")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_migrations_reentrant_and_metadata_matches(client):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    login(client)
    source, _ = material(client)
    command.upgrade(Config("alembic.ini"), "head")
    assert client.get("/api/v1/materials/" + source["id"]).status_code == 200
    with client.app.state.store.engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), metadata) == []


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="Requires PostgreSQL",
)
def test_postgres_concurrent_edits_have_one_winner(client):
    login(client)
    source, _ = material(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda text: (
                    client.put(
                        "/api/v1/materials/" + source["id"], json=revision(source, text=text)
                    ).status_code
                ),
                ["Первая правка", "Вторая правка"],
            )
        )
    assert sorted(results) == [200, 409]
    with client.app.state.store.engine.connect() as conn:
        assert (
            len(conn.execute(select(versions).where(versions.c.material_id == source["id"])).all())
            == 2
        )


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="Requires PostgreSQL",
)
def test_postgres_concurrent_create_is_idempotent(client):
    login(client)
    body = {"request_key": str(uuid4()), "title": "Повтор", "text": "Один материал"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post("/api/v1/materials", json=body), range(2)))
    assert [x.status_code for x in responses] == [201, 201]
    assert responses[0].json()["id"] == responses[1].json()["id"]
