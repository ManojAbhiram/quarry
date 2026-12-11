from unittest.mock import AsyncMock

import aiosmtplib

from app.core.config import settings
from app.services import email


SUGGESTION = {"name": "Riley", "email": "visitor@example.com", "message": "Add a team size filter."}


def test_public_suggestion_delivers_to_admin_with_reply_to(client, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(email, "_deliver", send)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "sender@example.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "test-smtp-password")
    monkeypatch.setattr(settings, "SUGGESTIONS_ADMIN_EMAIL", "admin@example.com", raising=False)

    response = client.post("/api/product-suggestions", json=SUGGESTION)

    assert response.status_code == 201
    message = send.await_args.args[0]
    assert message["To"] == "admin@example.com"
    assert message["Reply-To"] == SUGGESTION["email"]
    assert SUGGESTION["message"] in message.get_payload(decode=True).decode()


def test_suggestion_validation_and_delivery_errors(client, monkeypatch):
    send = AsyncMock(side_effect=aiosmtplib.SMTPException("provider details"))
    monkeypatch.setattr(email, "_deliver", send)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "inbox@example.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "test-smtp-password")
    monkeypatch.setattr(settings, "SUGGESTIONS_ADMIN_EMAIL", "", raising=False)

    invalid = client.post("/api/product-suggestions", json={**SUGGESTION, "message": "  "})
    assert invalid.status_code == 422
    send.assert_not_awaited()

    failed = client.post("/api/product-suggestions", json=SUGGESTION)
    assert failed.status_code == 502
    assert "provider details" not in failed.text
    assert send.await_args.args[0]["To"] == "inbox@example.com"


def test_suggestion_rate_limit_stops_repeated_email_delivery(client, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(email, "_deliver", send)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "sender@example.com")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "test-smtp-password")
    monkeypatch.setattr(settings, "SUGGESTIONS_ADMIN_EMAIL", "admin@example.com")

    for _ in range(3):
        assert client.post("/api/product-suggestions", json=SUGGESTION).status_code == 201
    limited = client.post("/api/product-suggestions", json=SUGGESTION)

    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0
    assert send.await_count == 3
