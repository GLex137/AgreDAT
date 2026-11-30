"""Owner-scoped preferences. API keys are encrypted with a separately mounted AES key."""

import base64
import json
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import insert, select, update

from .analysis import AnalysisError, AnalysisSettings
from .storage import owners, provider_settings

PROFILE_FIELDS = (
    "model",
    "enabled",
    "local_url",
    "monthly_usd",
    "per_run_usd",
    "input_usd_per_million",
    "output_usd_per_million",
    "max_output_tokens",
    "timeout_seconds",
)


class ProviderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["openrouter", "llama.cpp", "ollama"]
    model: str = Field(default="", max_length=200)
    enabled: bool = False
    token: SecretStr | None = Field(default=None, max_length=4096)
    clear_token: bool = False
    local_url: str = Field(default="http://host.docker.internal:8080/v1", max_length=300)
    monthly_usd: Decimal = Field(default=Decimal(0), ge=0, le=100000, decimal_places=8)
    per_run_usd: Decimal = Field(default=Decimal(0), ge=0, le=10000, decimal_places=8)
    input_usd_per_million: Decimal = Field(default=Decimal(0), ge=0, le=10000, decimal_places=8)
    output_usd_per_million: Decimal = Field(default=Decimal(0), ge=0, le=10000, decimal_places=8)
    max_output_tokens: int = Field(default=2048, ge=1, le=8192)
    timeout_seconds: int = Field(default=60, ge=1, le=120)


class ProviderPreferences:
    def __init__(self, store, defaults, encryption_key):
        self.store, self.defaults, self.key = store, defaults, encryption_key

    def cipher(self):
        if len(self.key) != 32:
            raise AnalysisError("encryption", "Ключ шифрования настроек недоступен.", 503)
        return AESGCM(self.key)

    def encrypt(self, owner, token):
        nonce = secrets.token_bytes(12)
        raw = nonce + self.cipher().encrypt(nonce, token.encode(), (owner + ":openrouter").encode())
        return base64.b64encode(raw).decode()

    def decrypt(self, owner, token):
        if not token:
            return self.defaults.api_key
        try:
            raw = base64.b64decode(token, validate=True)
            return (
                self.cipher().decrypt(raw[:12], raw[12:], (owner + ":openrouter").encode()).decode()
            )
        except (InvalidTag, ValueError, UnicodeError):
            raise AnalysisError(
                "encryption", "Не удалось прочитать токен. Проверьте ключ шифрования.", 503
            ) from None

    def row(self, owner, conn):
        return (
            conn.execute(select(provider_settings).where(provider_settings.c.owner_id == owner))
            .mappings()
            .first()
        )

    def profiles(self, row):
        profiles = {}
        for provider in ("openrouter", "llama.cpp", "ollama"):
            cfg = (
                self.defaults
                if provider == self.defaults.provider
                else AnalysisSettings(
                    provider=provider,
                    local_url=(
                        "http://host.docker.internal:11434/v1"
                        if provider == "ollama"
                        else "http://host.docker.internal:8080/v1"
                    ),
                )
            )
            profiles[provider] = {key: getattr(cfg, key) for key in PROFILE_FIELDS}
        if row:
            profiles.update(json.loads(row["profiles_json"]))
        return profiles

    def public(self, owner):
        with self.store.engine.connect() as conn:
            row = self.row(owner, conn)
            return dict(
                provider=row["provider"] if row else self.defaults.provider,
                profiles=self.profiles(row),
                token_present=bool(row["token_ciphertext"] if row else self.defaults.api_key),
                token_storage_ready=len(self.key) == 32,
            )

    def effective(self, owner):
        with self.store.engine.connect() as conn:
            row = self.row(owner, conn)
            if not row:
                return self.defaults
            provider = row["provider"]
            # An explicitly cleared database token must never fall back to an environment token.
            key = (
                self.decrypt(owner, row["token_ciphertext"])
                if (provider == "openrouter" and row["token_ciphertext"])
                else ""
            )
            return AnalysisSettings(
                provider=provider,
                api_key=key if provider == "openrouter" else "",
                **self.profiles(row)[provider],
            )

    def save(self, owner, body):
        token = body.token.get_secret_value().strip() if body.token else ""
        if token and (body.provider != "openrouter" or any(ord(x) < 32 for x in token)):
            raise AnalysisError("token", "Токен OpenRouter содержит недопустимые символы.")
        if token and body.clear_token:
            raise AnalysisError("token", "Выберите замену либо удаление токена.")
        with self.store.engine.begin() as conn:
            conn.execute(select(owners.c.id).where(owners.c.id == owner).with_for_update()).first()
            row = self.row(owner, conn)
            profiles = self.profiles(row)
            profile = body.model_dump(mode="json", include=set(PROFILE_FIELDS))
            profile["model"] = body.model.strip()
            profiles[body.provider] = profile
            encrypted = (
                row["token_ciphertext"]
                if row
                else (self.encrypt(owner, self.defaults.api_key) if self.defaults.api_key else None)
            )
            if token:
                encrypted = self.encrypt(owner, token)
            elif body.clear_token:
                encrypted = None
            cfg = AnalysisSettings(
                provider=body.provider, api_key="configured" if encrypted else "", **profile
            )
            # Always validate the destination, even while analysis is disabled.
            if body.provider in ("llama.cpp", "ollama"):
                reason = replace(cfg, enabled=True, model=cfg.model or "validation").reason()
                if reason:
                    raise AnalysisError("settings", reason)
            if cfg.enabled and cfg.reason():
                raise AnalysisError("settings", cfg.reason())
            values = dict(
                provider=body.provider,
                profiles_json=json.dumps(profiles),
                token_ciphertext=encrypted,
                updated_at=datetime.now(UTC),
            )
            if row:
                conn.execute(
                    update(provider_settings)
                    .where(provider_settings.c.owner_id == owner)
                    .values(**values)
                )
            else:
                conn.execute(insert(provider_settings).values(owner_id=owner, **values))
            self.store.record(conn, owner, "settings.provider.update")
        return self.public(owner)
