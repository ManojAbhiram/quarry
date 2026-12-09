"""Versioned Fernet encryption for secrets stored at rest."""

import base64
import hashlib
import json
import re
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


@lru_cache(maxsize=1)
def _load_keys(active: str, configured: str, legacy: str, signing_secret: str) -> tuple[dict[str, Fernet], Fernet]:
    try:
        raw_keys = json.loads(configured) if configured else {}
        if not isinstance(raw_keys, dict) or any(not re.fullmatch(r"[A-Za-z0-9_-]+", k) for k in raw_keys):
            raise ValueError
        keys = {version: Fernet(key) for version, key in raw_keys.items()}
        legacy_key = legacy or base64.urlsafe_b64encode(hashlib.sha256(signing_secret.encode()).digest())
        legacy_fernet = Fernet(legacy_key)
    except (TypeError, ValueError):
        raise ValueError("Data encryption keys must be valid Fernet keys with alphanumeric version IDs.") from None
    if (active or configured) and active not in keys:
        raise ValueError("DATA_ENCRYPTION_ACTIVE_KEY must name a key in DATA_ENCRYPTION_KEYS.")
    return keys, legacy_fernet


def _keyring() -> tuple[dict[str, Fernet], Fernet]:
    return _load_keys(
        settings.DATA_ENCRYPTION_ACTIVE_KEY, settings.DATA_ENCRYPTION_KEYS,
        settings.DATA_ENCRYPTION_LEGACY_KEY, settings.SECRET_KEY,
    )


def validate_encryption_config() -> None:
    _keyring()


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a plaintext secret into a url-safe token string."""
    keys, legacy = _keyring()
    version = settings.DATA_ENCRYPTION_ACTIVE_KEY
    if not version:
        return legacy.encrypt(plaintext.encode()).decode()
    return f"{version}:{keys[version].encrypt(plaintext.encode()).decode()}"


def decrypt_secret(token: str) -> str:
    """Decrypt a token produced by encrypt_secret. Returns "" if it can't be read."""
    if not token:
        return ""
    keys, legacy = _keyring()
    version, delimiter, ciphertext = token.partition(":")
    key = keys.get(version) if delimiter else legacy
    if key is None:
        return ""
    try:
        return key.decrypt((ciphertext if delimiter else token).encode()).decode()
    except (InvalidToken, ValueError, TypeError):
        return ""


def mask_secret(plaintext: str) -> str:
    """Return a display-safe masked version, e.g. '••••••••a1b2'."""
    if not plaintext:
        return ""
    last4 = plaintext[-4:] if len(plaintext) >= 4 else plaintext
    return "••••••••" + last4
