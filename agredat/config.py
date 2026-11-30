"""Environment settings; secret values are read only from separate files."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from .analysis import AnalysisSettings


@dataclass(frozen=True)
class Settings:
    database_url: str
    admin_password: str
    admin_name: str = "owner"
    origin: str = "http://localhost:8000"
    secure_cookie: bool = False
    analysis: AnalysisSettings = field(default_factory=AnalysisSettings)
    encryption_key: bytes = field(default=b"", repr=False)

    @classmethod
    def from_env(cls):
        password = Path(os.environ["AGREDAT_PASSWORD_FILE"]).read_text().strip()
        if len(password) < 16:
            raise ValueError("Пароль владельца должен содержать не менее 16 символов.")
        url_file = os.environ.get("AGREDAT_DATABASE_URL_FILE")
        url = Path(url_file).read_text().strip() if url_file else os.environ["DATABASE_URL"]
        return cls(
            database_url=url,
            admin_password=password,
            admin_name=os.environ.get("AGREDAT_ADMIN_NAME", "owner"),
            origin=os.environ.get("AGREDAT_ORIGIN", "http://localhost:8000"),
            secure_cookie=os.environ.get("AGREDAT_SECURE_COOKIE", "false") == "true",
            encryption_key=bytes.fromhex(Path(cipher_file).read_text().strip())
            if (cipher_file := os.environ.get("AGREDAT_ENCRYPTION_KEY_FILE"))
            else b"",
            analysis=AnalysisSettings(
                provider=os.environ.get("AGREDAT_AI_PROVIDER", "openrouter"),
                model=os.environ.get("AGREDAT_AI_MODEL", ""),
                enabled=os.environ.get("AGREDAT_AI_ENABLED", "false") == "true",
                api_key=Path(key_file).read_text().strip()
                if (key_file := os.environ.get("AGREDAT_AI_KEY_FILE"))
                else "",
                local_url=os.environ.get(
                    "AGREDAT_LLAMA_URL", "http://host.docker.internal:8080/v1"
                ),
                monthly_usd=os.environ.get("AGREDAT_AI_MONTHLY_USD", "0"),
                per_run_usd=os.environ.get("AGREDAT_AI_PER_RUN_USD", "0"),
                input_usd_per_million=os.environ.get("AGREDAT_AI_INPUT_USD_PER_MILLION", "0"),
                output_usd_per_million=os.environ.get("AGREDAT_AI_OUTPUT_USD_PER_MILLION", "0"),
                max_output_tokens=int(os.environ.get("AGREDAT_AI_MAX_OUTPUT_TOKENS", "2048")),
                timeout_seconds=int(os.environ.get("AGREDAT_AI_TIMEOUT_SECONDS", "60")),
            ),
        )
