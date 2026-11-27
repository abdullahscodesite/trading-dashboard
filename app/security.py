"""Password login for the local website. Only a salted hash is stored."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from app import settings
from app.config import DATA_DIR

ROUNDS = 310_000
_failures: list[float] = []


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ROUNDS).hex()
    return f"{salt}${digest}"


def set_password(db, password: str) -> None:
    if len(password) < 8:
        raise ValueError("Use at least 8 characters.")
    settings.put(db, "password_hash", hash_password(password))


def has_password(db) -> bool:
    return bool(settings.get(db, "password_hash"))


def locked_out() -> bool:
    """Five wrong passwords in five minutes pauses logins."""
    cutoff = time.time() - 300
    _failures[:] = [t for t in _failures if t > cutoff]
    return len(_failures) >= 5


def check_password(db, password: str) -> bool:
    stored = settings.get(db, "password_hash")
    if not stored or locked_out():
        return False
    salt = stored.split("$")[0]
    ok = hmac.compare_digest(hash_password(password, salt), stored)
    if not ok:
        _failures.append(time.time())
    return ok


def session_secret() -> str:
    DATA_DIR.mkdir(exist_ok=True)
    f = DATA_DIR / "secret.key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip()
