import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import urlsplit

import keyring

from cli_expensetracker.models import normalize_username, validate_password

SESSION_DAYS = 30
_SCRYPT_N = 1 << 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_KEYRING_SERVICE = "cli-expensetracker"


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N,
        _SCRYPT_R,
        _SCRYPT_P,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        if len(stored_hash) > 128:
            return False
        algorithm, n, r, p, salt_text, digest_text = stored_hash.split("$")
        if algorithm != "scrypt":
            return False
        n_value, r_value, p_value = int(n), int(r), int(p)
        if n_value < 1 << 14 or n_value > 1 << 17 or r_value not in (8, 16) or p_value not in (1, 2):
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
        if len(salt) != 16 or len(expected) != 32:
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n_value,
            r=r_value,
            p=p_value,
            dklen=len(expected),
        )
    except (ValueError, TypeError, UnicodeError):
        return False
    return hmac.compare_digest(actual, expected)


@lru_cache(maxsize=1)
def dummy_password_hash() -> str:
    return hash_password("invalid-login-dummy-secret")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def credential_service(database_url: str) -> str:
    parsed = urlsplit(database_url)
    database_identity = f"{parsed.scheme}://{parsed.hostname}:{parsed.port or ''}{parsed.path}"
    fingerprint = hashlib.sha256(database_identity.encode("utf-8")).hexdigest()[:24]
    return f"{_KEYRING_SERVICE}:{fingerprint}"


def save_session(database_url: str, username: str, token: str) -> None:
    service = credential_service(database_url)
    keyring.set_password(service, normalize_username(username), token)
    keyring.set_password(service, "_active_user", normalize_username(username))


def load_session(database_url: str) -> tuple[str, str] | None:
    service = credential_service(database_url)
    username = keyring.get_password(service, "_active_user")
    if not username:
        return None
    token = keyring.get_password(service, username)
    if not token:
        return None
    return username, token


def clear_session(database_url: str, username: str) -> None:
    service = credential_service(database_url)
    keyring.delete_password(service, normalize_username(username))
    keyring.delete_password(service, "_active_user")


def issue_session() -> tuple[str, datetime]:
    return secrets.token_urlsafe(32), datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
