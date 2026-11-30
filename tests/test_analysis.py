"""Provider calls use injected fakes; no real API keys, model traffic or charges."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, select, update

from agredat.analysis import AnalysisSettings, ChatProvider, ProviderFailure
from agredat.api import create_app
from agredat.security import hash_password
from agredat.storage import analyses, owners, provider_settings

PASSWORD = "test-password-only-for-isolated-tests"
TOKEN = "test-only-never-a-real-provider-key"


class FakeProvider:
    def __init__(self):
        self.calls = 0
        self.failure = None
        self.quote = "Возможно"

    def complete(self, source):
        self.calls += 1
        if self.failure:
            raise self.failure
        return (
            json.dumps(
                {
                    "summary": "Возможность, не принятое решение.",
                    "items": [
                        {"kind": "идея", "text": "Возможно подключить модель.", "quote": self.quote}
                    ],
                }
            ),
            {"prompt_tokens": 10, "completion_tokens": 20},
            Decimal("0.001"),
        )


def login(client, name="owner"):
    response = client.post("/api/v1/auth/login", json={"name": name, "password": PASSWORD})
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["agredat_csrf"]
    return response.json()["owner_id"]


def material(client, text="Возможно подключим локальную модель."):
    response = client.post(
        "/api/v1/materials",
        json={"request_key": str(uuid4()), "title": "Синтетический источник", "text": text},
    )
    assert response.status_code == 201
    return response.json()


def run(client, source, consent=False):
    return client.post(
        f"/api/v1/materials/{source['id']}/analyses",
        json={"expected_version_id": source["current"]["id"], "allow_external": consent},
    )


@pytest.fixture
def context(settings):
    cfg = AnalysisSettings(
        provider="llama.cpp", model="fake-local", enabled=True, local_url="http://127.0.0.1:8080/v1"
    )
    app = create_app(replace(settings, analysis=cfg, encryption_key=b"x" * 32))
    provider = FakeProvider()
    app.state.analysis.provider_factory = lambda cfg: provider
    with TestClient(app) as client:
        owner = login(client)
        yield client, app, provider, owner


def test_analysis_provenance_repeat_and_markdown(context):
    client, app, provider, owner = context
    source = material(client)
    result = run(client, source).json()
    assert result["status"] == "succeeded"
    assert result["review_state"] == "unreviewed"
    assert result["source_hash"] == source["current"]["content_hash"]
    assert result["source_version_id"] == source["current"]["id"]
    item = result["knowledge"][0]
    assert source["current"]["text"][item["start"] : item["end"]] == item["quote"]
    assert run(client, source).json()["id"] == result["id"]
    assert provider.calls == 1
    response = client.get(f"/api/v1/analyses/{result['id']}/markdown")
    assert response.status_code == 200
    assert source["current"]["id"] in response.text
    assert "attachment" in response.headers["content-disposition"]


def test_edit_retains_previous_analysis_and_rejects_stale_start(context):
    client, app, provider, owner = context
    source = material(client)
    old = run(client, source).json()
    body = {
        key: source["current"][key] for key in ("title", "text", "comment", "kind", "project_ids")
    }
    body.update(expected_version_id=source["current"]["id"], comment="Другой контекст")
    edited = client.put(f"/api/v1/materials/{source['id']}", json=body).json()
    assert run(client, source).status_code == 409
    assert (
        client.get(f"/api/v1/materials/{source['id']}/analyses").json()["items"][0]["is_current"]
        is False
    )
    assert run(client, edited).json()["id"] != old["id"]
    assert provider.calls == 2


@pytest.mark.parametrize(
    "failure", [ProviderFailure("outcome_unknown"), ProviderFailure("provider_http", False)]
)
def test_failure_is_durable_and_never_retried(context, failure):
    client, app, provider, owner = context
    source = material(client)
    provider.failure = failure
    first = run(client, source).json()
    assert first["status"] == ("unknown" if failure.uncertain else "failed")
    assert run(client, source).json()["id"] == first["id"]
    assert provider.calls == 1
    assert client.get(f"/api/v1/analyses/{first['id']}/markdown").status_code == 409


def test_wrong_quote_is_not_saved_as_knowledge(context):
    client, app, provider, owner = context
    provider.quote = "Этой цитаты нет"
    result = run(client, material(client)).json()
    assert result["error_code"] == "unverified_provenance"
    assert result["markdown"] == ""
    assert result["knowledge"] == []
    assert result["actual_usd"] == "0.00100000"


def test_crashed_attempt_expires_to_unknown_without_another_call(context):
    client, app, provider, owner = context
    source = material(client)
    result = run(client, source).json()
    with app.state.store.engine.begin() as conn:
        conn.execute(
            update(analyses)
            .where(analyses.c.id == result["id"])
            .values(status="running", created_at=datetime.now(UTC) - timedelta(seconds=150))
        )
    again = run(client, source).json()
    assert again["status"] == "unknown"
    assert provider.calls == 1


def test_foreign_analysis_and_settings_are_isolated(context):
    client, app, provider, owner = context
    source = material(client)
    result = run(client, source).json()
    client.put("/api/v1/settings/providers", json={"provider": "openrouter", "token": TOKEN})
    with app.state.store.engine.begin() as conn:
        conn.execute(
            insert(owners).values(
                id=str(uuid4()), name="other", password_hash=hash_password(PASSWORD)
            )
        )
    login(client, "other")
    assert client.get(f"/api/v1/analyses/{result['id']}/markdown").status_code == 404
    assert run(client, source).status_code == 404
    assert client.get(f"/api/v1/materials/{source['id']}/analyses").status_code == 404
    assert client.get("/api/v1/settings/providers").json()["token_present"] is False


def test_token_encryption_preservation_clear_and_no_echo(context, caplog):
    client, app, provider, owner = context
    response = client.put(
        "/api/v1/settings/providers", json={"provider": "openrouter", "token": TOKEN}
    )
    assert response.status_code == 200
    assert response.json()["token_present"] is True
    assert TOKEN not in response.text
    assert TOKEN not in repr(app.state.preferences.defaults)
    with app.state.store.engine.connect() as conn:
        row = conn.execute(select(provider_settings)).mappings().one()
        assert TOKEN not in str(dict(row))
    assert app.state.preferences.effective(owner).api_key == TOKEN
    response = client.put(
        "/api/v1/settings/providers", json={"provider": "llama.cpp", "model": "fake"}
    )
    assert response.status_code == 200
    assert response.json()["token_present"] is True
    response = client.put("/api/v1/settings/providers", json={"provider": "openrouter"})
    assert response.json()["token_present"] is True
    assert app.state.preferences.effective(owner).api_key == TOKEN
    response = client.put(
        "/api/v1/settings/providers", json={"provider": "openrouter", "clear_token": True}
    )
    assert response.json()["token_present"] is False
    assert TOKEN not in caplog.text
    assert provider.calls == 0


def test_settings_auth_csrf_and_bad_values(context):
    client, app, provider, owner = context
    endpoint = "/api/v1/settings/providers"
    assert (
        client.put(
            endpoint, json={"provider": "openrouter"}, headers={"X-CSRF-Token": "bad"}
        ).status_code
        == 403
    )
    assert (
        client.put(
            endpoint, json={"provider": "llama.cpp", "local_url": "http://example.com/v1"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            endpoint, json={"provider": "openrouter", "monthly_usd": "NaN", "token": TOKEN}
        ).status_code
        == 422
    )
    response = client.put(
        endpoint, json={"provider": "openrouter", "token": TOKEN, "enabled": True}
    )
    assert response.status_code == 422
    assert TOKEN not in response.text
    client.cookies.clear()
    assert client.get(endpoint).status_code == 401


def test_disabled_openrouter_does_not_call_provider(context):
    client, app, provider, owner = context
    assert (
        client.put(
            "/api/v1/settings/providers", json={"provider": "openrouter", "token": TOKEN}
        ).status_code
        == 200
    )
    assert run(client, material(client), True).status_code == 409
    assert provider.calls == 0


def test_openrouter_consent_and_budget_before_call(context):
    client, app, provider, owner = context
    body = dict(
        provider="openrouter",
        model="fake/model",
        token=TOKEN,
        enabled=True,
        monthly_usd="1",
        per_run_usd="0.1",
        input_usd_per_million="1",
        output_usd_per_million="1",
    )
    assert client.put("/api/v1/settings/providers", json=body).status_code == 200
    source = material(client)
    assert run(client, source).status_code == 403
    assert provider.calls == 0
    result = run(client, source, True).json()
    assert result["status"] == "succeeded"
    assert Decimal(result["reserved_usd"]) > 0
    body["monthly_usd"] = "0.000001"
    assert client.put("/api/v1/settings/providers", json=body).status_code == 200
    response = run(client, material(client), True)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "budget"
    assert provider.calls == 1


def test_oversized_analysis_never_truncates_source(context):
    client, app, provider, owner = context
    source = material(client, "x" * 20001)
    assert run(client, source).status_code == 422
    assert provider.calls == 0
    assert client.get(f"/api/v1/materials/{source['id']}").json()["current"]["text"] == "x" * 20001


def test_postgres_duplicate_running_attempt_does_not_call_twice(context):
    if not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"):
        pytest.skip("requires PostgreSQL row locks")
    client, app, provider, owner = context
    source = material(client)
    started, release = threading.Event(), threading.Event()
    original = provider.complete

    def blocked(source):
        started.set()
        assert release.wait(10)
        return original(source)

    provider.complete = blocked
    args = (owner, UUID(source["id"]), UUID(source["current"]["id"]), False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(app.state.analysis.start, *args)
        assert started.wait(10)
        try:
            second = pool.submit(app.state.analysis.start, *args).result(timeout=10)
            assert second["status"] == "running"
        finally:
            release.set()
        assert first.result(timeout=10)["id"] == second["id"]
    assert provider.calls == 1


@pytest.mark.parametrize("provider_name", ["openrouter", "llama.cpp"])
def test_chat_adapter_contract_without_network(monkeypatch, context, provider_name):
    client, app, provider, owner = context
    source = material(client)
    original = app.state.store.get_material(owner, UUID(source["id"])).current
    captured = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            return json.dumps(
                {
                    "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
                    "usage": {"cost": 0.01, "prompt_tokens": 5},
                }
            ).encode()

    class Opener:
        def open(self, request, timeout):
            captured.append(request)
            return Reply()

    monkeypatch.setattr("agredat.analysis.build_opener", lambda *args: Opener())
    cfg = AnalysisSettings(
        provider=provider_name,
        model="test/model",
        enabled=True,
        api_key=TOKEN,
        monthly_usd="1",
        per_run_usd="1",
        input_usd_per_million="1",
        output_usd_per_million="1",
        local_url="http://127.0.0.1:8080/v1",
    )
    _, usage, cost = ChatProvider(cfg).complete(original)
    assert len(captured) == 1
    request = captured[0]
    payload = json.loads(request.data)
    assert payload["model"] == cfg.model
    assert payload["messages"][1]["content"].find(original.text) >= 0
    assert request.headers.get("Authorization") == (
        "Bearer " + TOKEN if provider_name == "openrouter" else None
    )
    assert request.full_url == (
        "https://openrouter.ai/api/v1/chat/completions"
        if provider_name == "openrouter"
        else "http://127.0.0.1:8080/v1/chat/completions"
    )
    assert usage["prompt_tokens"] == 5
    assert cost == Decimal("0.01")
