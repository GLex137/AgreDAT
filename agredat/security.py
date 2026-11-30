"""Password hashing and session token generation; no passwords in logs."""

import hashlib
import secrets


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    hashed = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1, maxmem=67108864
    ).hex()
    return f"{salt}:{hashed}"


def verify_password(password: str, encoded: str) -> bool:
    salt = encoded.split(":", 1)[0]
    return secrets.compare_digest(hash_password(password, salt), encoded)
