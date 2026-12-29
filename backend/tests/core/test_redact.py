"""Increment 28: signing-link tokens stay out of logs and error reports."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.core.redact import (
    REDACTED,
    RedactSigningTokens,
    install_log_filter,
    redact,
    scrub_sentry_event,
)

TOKEN = "q3J9xK2mN8vL5pR7tW1yZ4aB6cD0eF2gH4iJ6kL8mN0"


def test_redact_replaces_the_token_segment_only() -> None:
    assert redact(f"/api/v1/sign/{TOKEN}") == f"/api/v1/sign/{REDACTED}"
    assert redact(f"/api/v1/sign/{TOKEN}/photos/12") == (
        f"/api/v1/sign/{REDACTED}/photos/12"
    )
    assert redact(f"https://app.vri.test/sign/{TOKEN}?x=1#top") == (
        f"https://app.vri.test/sign/{REDACTED}?x=1#top"
    )
    assert redact(f'GET "/sign/{TOKEN}" 200') == f'GET "/sign/{REDACTED}" 200'
    # Route templates and other routes are left as they are.
    assert redact("/api/v1/sign/{token}") == "/api/v1/sign/{token}"
    assert redact("/api/v1/itps/3/sign-links") == "/api/v1/itps/3/sign-links"
    assert redact("/api/v1/projects/7") == "/api/v1/projects/7"


def test_access_log_record_is_redacted() -> None:
    # Uvicorn's access log: the path is an argument, the status an int.
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", f"/api/v1/sign/{TOKEN}", "1.1", 200),
        None,
    )
    assert RedactSigningTokens().filter(record) is True
    message = record.getMessage()
    assert TOKEN not in message
    assert f"/api/v1/sign/{REDACTED}" in message
    assert message.endswith("200")


def test_every_logger_is_redacted_once_installed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    install_log_filter()
    install_log_filter()  # a second call changes nothing
    with caplog.at_level(logging.INFO):
        logging.getLogger("uvicorn.access").info("GET %s", f"/sign/{TOKEN}")
        logging.getLogger("app.anything").warning(f"failed for /sign/{TOKEN}")
        logging.getLogger("app.dict").info("%(path)s", {"path": f"/sign/{TOKEN}"})
    assert TOKEN not in caplog.text
    assert caplog.text.count(REDACTED) == 3


def test_sentry_event_is_scrubbed_everywhere() -> None:
    event = {
        "transaction": f"/api/v1/sign/{TOKEN}",
        "request": {
            "url": f"https://app.vri.test/api/v1/sign/{TOKEN}",
            "headers": {"Referer": f"https://app.vri.test/sign/{TOKEN}"},
        },
        "breadcrumbs": {"values": [{"data": {"url": f"/sign/{TOKEN}/photos/1"}}]},
        "exception": {"values": [{"value": f"bad link /sign/{TOKEN}"}]},
        "extra": {"pair": (f"/sign/{TOKEN}", 3), "n": 1, "none": None},
    }
    scrubbed = scrub_sentry_event(event, {})
    assert TOKEN not in repr(scrubbed)
    assert scrubbed["extra"]["n"] == 1
    assert scrubbed["extra"]["pair"] == (f"/sign/{REDACTED}", 3)


def test_signing_responses_send_no_referrer(client: TestClient) -> None:
    response = client.get(f"/api/v1/sign/{TOKEN}")
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-store"
    other = client.get("/api/v1/utils/health-check/")
    assert "Referrer-Policy" not in other.headers
