"""Offline conflicts are never silent (rebuild increment 30).

A phone that edits a record with no signal sends the edit later, with the
version of the row it was made against in the ``If-Match`` header (the
``row_version`` the API and the sync service give out; a database trigger
moves it on with every change, so only the server sets it). The edit routes
that take offline edits — ``PUT /inspections/{id}``, ``PUT /findings/{id}``,
``PATCH /findings/{id}/status`` and ``…/resolve``, ``PUT /pins/{id}``,
``PUT /itp-items/{id}`` and the matching deletes — do this, in one database
transaction with the row locked:

* the version still matches → the edit is applied as before;
* the row has moved on, but already holds exactly what the edit sets (a retry
  of an edit that went through, or two people who made the same change) →
  nothing is written and the current row is returned;
* otherwise nothing is applied — no field is merged, whatever it is: Pass /
  Fail, a release and its conditions, a measurement, a pin position, a
  deletion, a note — and the server keeps both the server's values and the
  offline ones, with who made each and when (``sync_conflicts``), and answers
  409 with the record's id in ``X-Sync-Conflict``. Someone on the project
  then chooses one (``routes/sync_conflicts.py``). Until then the line takes
  no signature, so a release waits for the decision.

An offline edit to a record that was signed or signed off meanwhile, or to a
pin whose drawing was replaced by a new revision, is refused as before and is
kept the same way (``reason`` ``signed`` / ``superseded``), so its values are
not lost either. Requests without ``If-Match`` (the screens, online) behave
exactly as before. New records (an added finding, photo or pin) are not
edits and still sync (increment 29 keeps their retries single).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Header, HTTPException, status
from sqlmodel import Session, SQLModel

from app.api.authz import current_email
from app.core.auth import AuthUser
from app.models import SyncConflict

IF_MATCH = "If-Match"
CHANGED_AT = "X-Changed-At"
CONFLICT_HEADER = "X-Sync-Conflict"

# A device clock this far ahead of the server is not believed.
CLOCK_SLACK = timedelta(minutes=10)

IfMatchHeader = Annotated[
    str | None,
    Header(
        alias=IF_MATCH,
        description=(
            "The row_version this change was made against (sent by the app's "
            "offline queue). If the record has changed since, nothing is "
            "applied: both versions are kept for review and the answer is 409 "
            "with X-Sync-Conflict. Leave out to change the record as it is now."
        ),
    ),
]
ChangedAtHeader = Annotated[
    str | None,
    Header(
        alias=CHANGED_AT,
        description="When the change was made on the device (ISO 8601).",
    ),
]

HELD = {
    "changed": (
        "Someone changed this on the server after your device's copy was "
        "taken. Your change was not applied; both versions are kept for the "
        "project team to choose from"
    ),
    "signed": (
        "This was signed or signed off after your device's copy was taken. "
        "Your change was not applied; it is kept for the project team to see"
    ),
    "superseded": (
        "This drawing was replaced by a new revision after your device's copy "
        "was taken. Your change was not applied; it is kept for the project "
        "team to see"
    ),
}


@dataclass(frozen=True)
class OfflineEdit:
    """What an edit request says about the copy it was made on."""

    version: int | None = None
    changed_at: datetime | None = None

    @property
    def offline(self) -> bool:
        return self.version is not None


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail
    )


def parse_version(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if text.startswith("W/"):
        text = text[2:]
    text = text.strip('"').strip()
    if not text.isdigit() or len(text) > 9:
        raise _unprocessable(
            "If-Match must be the record's row_version, a whole number"
        )
    return int(text)


def parse_changed_at(raw: str | None, now: datetime | None = None) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        when = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    now = now or datetime.now(UTC)
    if when > now + CLOCK_SLACK:
        return None
    return when


def offline_edit(if_match: str | None, changed_at: str | None) -> OfflineEdit:
    return OfflineEdit(parse_version(if_match), parse_changed_at(changed_at))


def lock_row[Row: SQLModel](session: Session, row: Row) -> Row:
    """The row, re-read and held until the transaction ends."""
    session.refresh(row, with_for_update=True)
    return row


def stamp(row: Any, user: AuthUser) -> None:
    """Who changed the row last (kept so a conflict can name them)."""
    row.updated_by = current_email(user)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def same_value(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return (a is None or a == "") and (b is None or b == "")
    left, right = _number(a), _number(b)
    if left is not None and right is not None:
        return abs(left - right) < 5e-4
    if isinstance(a, str) and isinstance(b, str):
        return a.strip() == b.strip()
    return bool(a == b)


def json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


@dataclass
class Target:
    """The record an edit is about."""

    table: str
    row: Any
    project_id: int
    label: str
    # The server's values to compare with (and keep), by the edit's field
    # names; fields not given are read off the row.
    current: dict[str, Any] | None = None

    def server_value(self, field: str) -> Any:
        if self.current is not None and field in self.current:
            return self.current[field]
        return getattr(self.row, field, None)


def _held(
    session: Session,
    target: Target,
    values: dict[str, Any],
    edit: OfflineEdit,
    user: AuthUser,
    *,
    reason: str,
    operation: str,
    detail: str | None = None,
) -> HTTPException:
    row = target.row
    fields: Iterable[str] = values.keys() if operation == "edit" else ()
    conflict = SyncConflict(
        project_id=target.project_id,
        table_name=target.table,
        row_id=row.id,
        operation=operation,
        reason=reason,
        label=target.label[:255],
        base_version=edit.version,
        server_version=getattr(row, "row_version", None),
        server_values={f: json_value(target.server_value(f)) for f in fields},
        server_by=getattr(row, "updated_by", None),
        server_at=getattr(row, "updated_at", None) or getattr(row, "created_at", None),
        offline_values={f: json_value(v) for f, v in values.items()}
        if operation == "edit"
        else {"deleted": True},
        offline_by=current_email(user),
        offline_by_sub=user.sub,
        offline_at=edit.changed_at,
    )
    session.add(conflict)
    session.commit()
    session.refresh(conflict)
    message = HELD[reason]
    if detail and reason != "changed":
        message = f"{message} ({detail.rstrip('.')})"
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=message,
        headers={CONFLICT_HEADER: str(conflict.id)},
    )


def already_applied(target: Target, values: dict[str, Any]) -> bool:
    return bool(values) and all(
        same_value(target.server_value(field), value) for field, value in values.items()
    )


def check(
    session: Session,
    target: Target,
    values: dict[str, Any],
    edit: OfflineEdit,
    user: AuthUser,
) -> bool:
    """True: apply the edit. False: the row already says this (answer it as
    it is). Raises 409 (and keeps both versions) when it was changed since.

    Call with the row locked (``lock_row``) and before changing anything.
    """
    if not edit.offline or target.row.row_version == edit.version:
        return True
    if already_applied(target, values):
        return False
    raise _held(session, target, values, edit, user, reason="changed", operation="edit")


def check_delete(
    session: Session, target: Target, edit: OfflineEdit, user: AuthUser
) -> None:
    """A deletion is applied only to the version it was made against."""
    if not edit.offline or target.row.row_version == edit.version:
        return
    raise _held(session, target, {}, edit, user, reason="changed", operation="delete")


def guarded(
    session: Session,
    target: Target,
    values: dict[str, Any] | None,
    edit: OfflineEdit,
    user: AuthUser,
    rule: Callable[[], None],
    *,
    reason: str = "signed",
) -> bool:
    """Run a lock rule (``ensure_inspection_open`` and the like).

    True: the rule passed. An offline change it refuses with 409 is kept
    (``reason``) before the refusal goes back — unless the record already
    says what the change says (a retry of an edit made before the lock):
    then False, and the caller answers the record as it is.
    """
    try:
        rule()
        return True
    except HTTPException as exc:
        if exc.status_code != status.HTTP_409_CONFLICT or not edit.offline:
            raise
        if values is not None and already_applied(target, values):
            return False
        operation = "edit" if values is not None else "delete"
        raise _held(
            session,
            target,
            values or {},
            edit,
            user,
            reason=reason,
            operation=operation,
            detail=str(exc.detail),
        ) from exc


WAITING = (
    "A change made offline disagrees with this line — waiting for the "
    "project team to choose which one stands"
)
