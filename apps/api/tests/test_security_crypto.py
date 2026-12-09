import base64
import hashlib
import json

import pytest
from cryptography.fernet import Fernet

from app.core.config import settings
from app.core.security_crypto import decrypt_secret, encrypt_secret


def test_data_key_rotation_preserves_old_and_legacy_ciphertext(monkeypatch):
    legacy_token = encrypt_secret("legacy")
    first, second = (Fernet.generate_key().decode() for _ in range(2))
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", json.dumps({"one": first, "two": second}), raising=False)
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_ACTIVE_KEY", "one", raising=False)
    old_token = encrypt_secret("first key")
    assert old_token.startswith("one:")

    monkeypatch.setattr(settings, "DATA_ENCRYPTION_ACTIVE_KEY", "two")
    new_token = encrypt_secret("second key")
    assert new_token.startswith("two:")
    assert decrypt_secret(legacy_token) == "legacy"
    legacy_key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()).decode()
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_LEGACY_KEY", legacy_key)
    monkeypatch.setattr(settings, "SECRET_KEY", "replacement-signing-secret")
    assert decrypt_secret(legacy_token) == "legacy"
    assert decrypt_secret(old_token) == "first key"
    assert decrypt_secret(new_token) == "second key"
    assert decrypt_secret("missing:" + new_token.split(":", 1)[1]) == ""


def test_misconfigured_active_key_does_not_fall_back_to_signing_secret(monkeypatch):
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", "{}", raising=False)
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_ACTIVE_KEY", "missing", raising=False)
    with pytest.raises(ValueError, match="DATA_ENCRYPTION_ACTIVE_KEY"):
        encrypt_secret("test")
