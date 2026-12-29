"""Keep signing-link tokens out of logs and error reports (increment 28).

A no-account signing link is ``<APP_PUBLIC_URL>/sign/<token>`` and the page
calls ``/api/v1/sign/<token>``. Whoever holds the token can sign, so it must
not end up in an access log line, an application log or a Sentry event.
Everything here replaces the path segment after ``/sign/`` with
``[redacted]``; route templates such as ``/sign/{token}`` are left alone.
"""

import logging
import re
from typing import Any

REDACTED = "[redacted]"

_SIGN_SEGMENT = re.compile(r"(/sign/)[^/?#\s\"'<>{}]+")


def redact(text: str) -> str:
    """``text`` with every signing token replaced by ``[redacted]``."""
    if "/sign/" not in text:
        return text
    return _SIGN_SEGMENT.sub(rf"\g<1>{REDACTED}", text)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub(item) for item in value)
    return value


class RedactSigningTokens(logging.Filter):
    """Logging filter that redacts tokens in the message and its arguments.

    Uvicorn's access log passes the request path as an argument, so both the
    format string and every argument are scrubbed.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if record.args:
            record.args = _scrub(record.args)
        return True


_installed = False


def install_log_filter() -> None:
    """Redact tokens in every log record this process creates.

    Wrapping the record factory covers every logger and handler, including
    uvicorn's access log, whichever of them is configured later.
    """
    global _installed
    if _installed:
        return
    previous = logging.getLogRecordFactory()
    redactor = RedactSigningTokens()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        redactor.filter(record)
        return record

    logging.setLogRecordFactory(factory)
    _installed = True


def scrub_sentry_event(event: Any, _hint: Any = None) -> Any:
    """Sentry ``before_send`` / ``before_send_transaction``: redact tokens.

    Walks the whole event (request URL, transaction name, breadcrumbs,
    exception messages, local variables) so no field is missed.
    """
    return _scrub(event)
