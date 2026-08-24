"""Security utilities: password hashing, API-key generation/hashing, session
signing and OpenRouter-key encryption at rest.

Nothing here is security theater: passwords use bcrypt (directly, to avoid the
passlib/bcrypt version conflict), API keys are stored only as hashes
(plaintext returned once), and the admin OpenRouter key is encrypted with
Fernet using a key derived from the app secret so it never sits in plaintext
in the database.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import string
import bcrypt
from typing import Tuple

from cryptography.fernet import Fernet

from app.config import get_secret_key, get_settings

# --- Passwords (native bcrypt) ---
def hash_password(password: str) -> str:
    # bcrypt limits input to 72 bytes
    pw = password.encode("utf-8")[:72]
    return bcrypt.hashpw(pw, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        pw = password.encode("utf-8")[:72]
        return bcrypt.checkpw(pw, hashed.encode("utf-8"))
    except Exception:
        return False


# --- API keys ---
def generate_api_key() -> Tuple[str, str, str]:
    """Return (plaintext_key, key_hash, prefix).

    The plaintext is shown to the admin exactly once. Only key_hash is stored.
    """
    alphabet = string.ascii_letters + string.digits
    rand = "".join(secrets.choice(alphabet) for _ in range(32))
    plaintext = f"sk-gw-{rand}"
    key_hash = hash_api_key(plaintext)
    prefix = plaintext[:11]
    return plaintext, key_hash, prefix


def hash_api_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def verify_api_key(plaintext: str, key_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(plaintext), key_hash)


# --- Session signing (itsdangerous-style, self-contained) ---
def sign_session(payload: str) -> str:
    """Return a signed token 'payload.sig' using HMAC-SHA256."""
    secret = get_secret_key(get_settings()).encode("utf-8")
    sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def unsign_session(token: str) -> str | None:
    """Return payload if signature valid, else None."""
    if "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    secret = get_secret_key(get_settings()).encode("utf-8")
    expected = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if hmac.compare_digest(expected, sig):
        return payload
    return None


# --- OpenRouter key encryption at rest ---
def _fernet() -> Fernet:
    secret = get_secret_key(get_settings()).encode("utf-8")
    # Derive a 32-byte URL-safe key from the app secret.
    key = base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    return Fernet(key)


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str) -> str:
    return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
