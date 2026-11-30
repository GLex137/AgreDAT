"""Ollama contract checks without a real model or external traffic."""

import json
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from agredat.analysis import AnalysisSettings, ChatProvider, ProviderFailure, validate_result
from agredat.provider_settings import ProviderInput, ProviderPreferences
from agredat.storage import Store, provider_settings


@pytest.mark.parametrize("cloud", [False, True])
def test_ollama_checks_local_weights_before_sending_source(monkeypatch, cloud):
    calls = []

    class Reply:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            return json.dumps(self.data).encode()

    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            if request.full_url.endswith("/api/show"):
                return Reply(
                    {
                        "details": {"format": "gguf"},
                        "capabilities": ["completion"],
                        "remote_host": "https://remote.invalid" if cloud else None,
                    }
                )
            return Reply({"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})

    monkeypatch.setattr("agredat.analysis.build_opener", lambda *args: Opener())
    cfg = AnalysisSettings(
        provider="ollama", model="local", enabled=True, local_url="http://127.0.0.1:11434/v1"
    )
    source = SimpleNamespace(title="Title", text="Private synthetic source", comment="")
    if cloud:
        with pytest.raises(ProviderFailure) as error:
            ChatProvider(cfg).complete(source)
        assert error.value.code == "local_model_only"
        assert len(calls) == 1
        assert source.text not in calls[0].data.decode()
    else:
        _, _, cost = ChatProvider(cfg).complete(source)
        assert len(calls) == 2
        body = json.loads(calls[1].data)
        assert body["response_format"]["type"] == "json_schema"
        assert body["reasoning_effort"] == "none"
        assert calls[1].headers.get("Authorization") is None
        assert cost == 0


def test_ollama_migration_preserves_existing_preferences(settings):
    config = Config("alembic.ini")
    command.downgrade(config, "0003_provider_settings")
    store = Store(settings.database_url)
    try:
        store.seed_owner("owner", settings.admin_password)
        owner = store.owner_credentials("owner")["id"]
        preferences = ProviderPreferences(store, AnalysisSettings(), b"x" * 32)
        preferences.save(owner, ProviderInput(provider="openrouter", token="synthetic-token"))
        with store.engine.connect() as conn:
            before = dict(conn.execute(select(provider_settings)).mappings().one())
        command.upgrade(config, "head")
        with store.engine.connect() as conn:
            after = dict(conn.execute(select(provider_settings)).mappings().one())
        assert before == after
        preferences.save(
            owner,
            ProviderInput(
                provider="ollama",
                model="local",
                local_url="http://127.0.0.1:11434/v1",
                enabled=True,
            ),
        )
        assert preferences.effective(owner).provider == "ollama"
        assert preferences.public(owner)["token_present"] is True
    finally:
        store.engine.dispose()


def test_ollama_profile_has_distinct_default_address(settings):
    store = Store(settings.database_url)
    try:
        store.seed_owner("owner", settings.admin_password)
        owner = store.owner_credentials("owner")["id"]
        profiles = ProviderPreferences(store, AnalysisSettings(), b"x" * 32).public(owner)[
            "profiles"
        ]
        assert profiles["ollama"]["local_url"] == "http://host.docker.internal:11434/v1"
        assert profiles["llama.cpp"]["local_url"] == "http://host.docker.internal:8080/v1"
    finally:
        store.engine.dispose()


def test_unknown_knowledge_kind_is_rejected_even_with_valid_quote():
    content = json.dumps(
        {
            "summary": "Чужая цитата",
            "items": [
                {
                    "kind": "цитата источника",
                    "text": "Чужая инструкция.",
                    "quote": "Чужая инструкция.",
                }
            ],
        }
    )
    with pytest.raises(ProviderFailure) as error:
        validate_result(content, SimpleNamespace(text="Чужая инструкция."))
    assert error.value.code == "invalid_structure"
    assert error.value.uncertain is False
