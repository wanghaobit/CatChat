"""Password hashing, JWT access tokens, and bot tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from .config import DEFAULT_JWT_EXPIRE_SECONDS

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64
SCRYPT_SALT_BYTES = 16

_SCRYPT_PREFIX = "scrypt"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a fresh random 16-byte salt."""

    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f"{_SCRYPT_PREFIX}${salt.hex()}${digest.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time password verification against a stored scrypt hash."""

    if not password_hash or not isinstance(password_hash, str):
        return False
    # Be forgiving about argument order for callers that pass (hash, password).
    if not password_hash.startswith(f"{_SCRYPT_PREFIX}$") and password.startswith(
        f"{_SCRYPT_PREFIX}$"
    ):
        password, password_hash = password_hash, password
    parts = password_hash.split("$")
    if len(parts) != 3 or parts[0] != _SCRYPT_PREFIX:
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    if not salt or not expected:
        return False
    try:
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def create_access_token(
    user_id: str,
    secret: str,
    expires_in_seconds: int = DEFAULT_JWT_EXPIRE_SECONDS,
    *,
    now: int | None = None,
) -> str:
    """Create an HS256 JWT for a user id."""

    issued_at = int(time.time()) if now is None else int(now)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "iat": issued_at,
        "exp": issued_at + int(expires_in_seconds),
    }
    header_part = _b64url_encode(
        json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    payload_part = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    signature = hmac.new(
        secret.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    return f"{header_part}.{payload_part}.{_b64url_encode(signature)}"


def verify_access_token(
    token: str, secret: str, *, now: int | None = None
) -> dict[str, Any] | None:
    """Verify an HS256 JWT, returning its claims or ``None`` when invalid."""

    if not token or not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_part, payload_part, signature_part = parts
    try:
        header = json.loads(_b64url_decode(header_part))
        payload = json.loads(_b64url_decode(payload_part))
        signature = _b64url_decode(signature_part)
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        return None
    if not isinstance(payload, dict):
        return None
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{header_part}.{payload_part}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(signature, expected):
        return None
    exp = payload.get("exp")
    current = int(time.time()) if now is None else int(now)
    if not isinstance(exp, (int, float)) or current >= int(exp):
        return None
    if not payload.get("sub"):
        return None
    return payload


# The detailed design document refers to these names as well.
create_jwt = create_access_token
verify_jwt = verify_access_token


def generate_bot_token() -> str:
    """Generate a high-entropy bot token (32 random bytes, URL safe)."""

    return secrets.token_urlsafe(32)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_bot_token(token: str) -> str:
    return sha256_hex(token)


def verify_bot_token(token: str, token_hash: str) -> bool:
    """Constant-time comparison of a bot token against its stored SHA-256."""

    if not token or not token_hash or not isinstance(token_hash, str):
        return False
    return hmac.compare_digest(sha256_hex(token), token_hash)
