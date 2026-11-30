"""Create unique local Docker secrets. Never overwrite existing credentials."""

import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]
directory = root / ".secrets"
directory.mkdir(exist_ok=True)
for name, value in (
    ("owner_password", secrets.token_urlsafe(24)),
    ("db_password", secrets.token_hex(24)),
    ("encryption_key", secrets.token_hex(32)),
):
    target = directory / name
    if not target.exists():
        with target.open("x", encoding="utf-8") as file:
            file.write(value)
url_file = directory / "database_url"
if not url_file.exists():
    password = (directory / "db_password").read_text().strip()
    with url_file.open("x", encoding="utf-8") as file:
        file.write(f"postgresql+psycopg://agredat:{password}@db:5432/agredat")
print("Локальные секреты подготовлены в .secrets. Имя входа: owner.")
print("Пароль владельца находится в .secrets/owner_password; не публикуйте этот файл.")
